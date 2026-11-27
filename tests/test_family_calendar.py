from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from family_calendar import (FamilyJournal, activity_from_event, execute_one,
                             load_config, plan, UnclassifiedSource, calendar_only_activity)
from family_calendar_demo import SyntheticCalendar, run_demo
from family_rsvp import Hold, Invitation, Journal as RsvpJournal


EXAMPLE = Path(__file__).resolve().parents[1] / "config/examples/family.example.json"


def setup(tmp_path):
    config = load_config(EXAMPLE)
    journal_root = tmp_path / "private"
    journal_root.mkdir(mode=0o700)
    intents = journal_root / "intents"
    intents.mkdir(mode=0o700)
    transport = SyntheticCalendar(journal_root, config.family_calendar_id)
    journal = FamilyJournal(intents)
    event = {"id": "synthetic-ical-event-1", "iCalUID": "synthetic-uid@example.invalid",
             "status": "confirmed", "summary": "Träning i Exempelhallen",
             "start": {"dateTime": "2026-12-02T17:00:00+01:00"},
             "end": {"dateTime": "2026-12-02T18:00:00+01:00"},
             "location": "Exempelhallen"}
    source = activity_from_event(config, config.sources[0].calendar_id, event)
    return config, source, transport, journal, journal_root, event


def action(config, source, transport, **kwargs):
    result = plan(config, (source,), transport.list_events(),
                  source_complete=True, destination_complete=True, **kwargs)
    assert len(result) == 1
    return result[0]


def create(config, source, transport, journal):
    chosen = action(config, source, transport)
    assert chosen.operation == "CREATE"
    return execute_one(config, source, chosen, transport, journal,
                       source_complete=True, destination_complete=True)


def test_ical_create_readback_reuse_and_persistent_journal(tmp_path):
    config, source, transport, journal, root, _ = setup(tmp_path)
    event_id = create(config, source, transport, journal)
    assert event_id and transport.writes == 1
    receipt = journal.committed_create(source.identity)
    assert receipt["phase"] == "COMMITTED" and receipt["readback"] == "VERIFIED_COMMITTED"
    restarted_transport = SyntheticCalendar(root, config.family_calendar_id)
    restarted_journal = FamilyJournal(root / "intents")
    assert action(config, source, restarted_transport, family_journal=restarted_journal).operation == "REUSE"
    assert restarted_journal.committed_create(source.identity)["event_id"] == event_id
    assert restarted_transport.writes == 0


def test_exact_source_change_updates_once(tmp_path):
    config, source, transport, journal, _, _ = setup(tmp_path)
    event_id = create(config, source, transport, journal)
    changed = replace(source, activity="Träning flyttad", location="Ny hall")
    chosen = action(config, changed, transport)
    assert chosen.operation == "UPDATE" and chosen.event_id == event_id
    execute_one(config, changed, chosen, transport, journal,
                source_complete=True, destination_complete=True)
    assert transport.writes == 2
    assert action(config, changed, transport).operation == "REUSE"


def test_verified_no_cancels_only_bound_managed_copy(tmp_path):
    config, source, transport, journal, root, _ = setup(tmp_path)
    event_id = create(config, source, transport, journal)
    rsvp_root = root / "rsvp"
    rsvp_root.mkdir(mode=0o700)
    rsvp = RsvpJournal(rsvp_root)
    invitation = Invitation(source.child_id, source.child_id, "team", source.activity,
                            source.start, source.location, source.end,
                            "https://team.example.invalid/anmalan/synthetic", "synthetic-personal-id",
                            "RSVP-" + "A" * 32)
    rsvp.put(invitation, {"phase": "COMMITTED", "submission_diagnostic": "VERIFIED_COMMITTED",
                          "decision": "NO", "child_id": source.child_id,
                          "activity": source.activity, "starts_at": source.start.isoformat()})
    bindings = {source.identity: invitation}
    chosen = action(config, source, transport, no_bindings=bindings,
                    rsvp_journal=rsvp, family_journal=journal)
    assert chosen.operation == "CANCEL" and chosen.event_id == event_id
    execute_one(config, source, chosen, transport, journal, source_complete=True,
                destination_complete=True, no_bindings=bindings, rsvp_journal=rsvp)
    assert transport.get_exact(event_id)["status"] == "cancelled"
    assert action(config, source, transport, no_bindings=bindings,
                  rsvp_journal=rsvp, family_journal=journal).operation == "HOLD"
    assert transport.writes == 2


def test_unbound_no_holds_without_cancel(tmp_path):
    config, source, transport, journal, root, _ = setup(tmp_path)
    create(config, source, transport, journal)
    invitation = Invitation(source.child_id, source.child_id, "team", source.activity,
                            source.start, source.location, source.end,
                            "https://team.example.invalid/anmalan/synthetic", "synthetic-personal-id",
                            "RSVP-" + "B" * 32)
    rsvp_root = root / "rsvp"
    rsvp_root.mkdir(mode=0o700)
    rsvp = RsvpJournal(rsvp_root)
    rsvp.put(invitation, {"phase": "COMMITTED", "submission_diagnostic": "VERIFIED_COMMITTED",
                          "decision": "NO", "child_id": "other-child",
                          "activity": source.activity, "starts_at": source.start.isoformat()})
    assert action(config, source, transport, no_bindings={source.identity: invitation},
                  rsvp_journal=rsvp, family_journal=journal).reason == "NO_BINDING_UNVERIFIED"
    assert transport.writes == 1


def test_incomplete_or_ambiguous_inventory_holds(tmp_path):
    config, source, transport, journal, _, _ = setup(tmp_path)
    assert plan(config, (source,), (), source_complete=False,
                destination_complete=True)[0].operation == "HOLD"
    assert plan(config, (source,), (), source_complete=True,
                destination_complete=False)[0].operation == "HOLD"
    duplicate = {"id": "manual", "summary": f"{source.child_id} – {source.activity}",
                 "start": {"dateTime": source.start.isoformat()},
                 "calendar_id": config.family_calendar_id}
    assert plan(config, (source,), (duplicate,), source_complete=True,
                destination_complete=True)[0].reason == "DESTINATION_AMBIGUOUS"
    with pytest.raises(Hold):
        execute_one(config, source, plan(config, (source,), (),
                    source_complete=True, destination_complete=True)[0],
                    transport, journal, source_complete=False,
                    destination_complete=True)
    assert transport.writes == 0


def test_bad_identity_holds(tmp_path):
    config, source, transport, _, _, event = setup(tmp_path)
    with pytest.raises(Hold):
        activity_from_event(config, "other@example.invalid", event)
    with pytest.raises(Hold):
        activity_from_event(config, source.calendar_id, {**event, "iCalUID": ""})
    wrong_child = replace(source, child_id="other-child")
    assert action(config, wrong_child, transport).reason == "SOURCE_IDENTITY_UNVERIFIED"
    create(config, source, transport, FamilyJournal((tmp_path / "private" / "intents")))
    copy = transport.list_events()[0]
    conflicting = {**copy, "extendedProperties": {"private": {
        **copy["extendedProperties"]["private"], "child_id": "other-child"}}}
    assert plan(config, (source,), (conflicting,), source_complete=True,
                destination_complete=True)[0].reason == "COPY_IDENTITY_CONFLICT"


def test_source_parse_keeps_uncertain_events_on_hold(tmp_path):
    config, source, _, _, _, event = setup(tmp_path)
    cases = (
        {**event, "summary": "Samling syntetisk"},
        {**event, "start": {"date": "2026-12-02"},
         "end": {"date": "2026-12-03"}},
        {**event, "status": "cancelled"},
        {**event, "status": "tentative"},
        {**event, "iCalUID": None},
        {**event, "location": None},
    )
    for candidate in cases:
        with pytest.raises(Hold, match="^FAMILY_ACTIVITY_UNVERIFIED$"):
            activity_from_event(config, source.calendar_id, candidate)
    ambiguous = replace(config, sources=(replace(config.sources[0],
                        match_prefixes=("Träning",)),))
    with pytest.raises(Hold, match="^FAMILY_ACTIVITY_UNVERIFIED$"):
        activity_from_event(ambiguous, source.calendar_id, event)


def test_shared_sportadmin_calendar_selects_one_child_and_never_duplicates(tmp_path):
    config, _, _, _, root, event = setup(tmp_path)
    shared = "shared-sportadmin@example.invalid"
    raw = json.loads(EXAMPLE.read_text())
    raw["sources"] = [
        {"calendar_id": shared, "child_id": "childa", "provider": "SportAdmin",
         "training_prefixes": ["Träning - Group A"], "match_prefixes": []},
        {"calendar_id": shared, "child_id": "childz", "provider": "SportAdmin",
         "training_prefixes": ["Träning - Trampolin träning onsdag"], "match_prefixes": []},
    ]
    path = root / "shared.json"
    path.write_text(json.dumps(raw))
    path.chmod(0o600)
    family = load_config(path)
    item = {**event, "summary": "Träning - Group A"}
    chosen = activity_from_event(family, shared, item)
    assert chosen.child_id == "childa"
    assert len(plan(family, (chosen,), (), source_complete=True,
                    destination_complete=True)) == 1
    with pytest.raises(Hold, match="^FAMILY_ACTIVITY_UNVERIFIED$"):
        activity_from_event(family, shared, {**item, "summary": "Träning - New team"})
    with pytest.raises(Hold, match="^FAMILY_ACTIVITY_UNVERIFIED$"):
        activity_from_event(family, shared, {**item, "summary": "Träning - Group A extra"})
    raw["sources"][1]["training_prefixes"] = ["Träning - Group A"]
    path.write_text(json.dumps(raw))
    with pytest.raises(Hold, match="^FAMILY_ACTIVITY_UNVERIFIED$"):
        activity_from_event(load_config(path), shared, item)


def test_calendar_only_shared_lifecycle_and_exact_cancel(tmp_path):
    config, _, transport, journal, root, event = setup(tmp_path)
    raw = json.loads(EXAMPLE.read_text())
    raw["calendar_only_sources"] = [{"id": "club-feed", "type": "calendar_only",
                                     "children": ["childz", "childa"]}]
    path = root / "calendar-only.json"
    path.write_text(json.dumps(raw)); path.chmod(0o600)
    config = load_config(path)
    assert config.calendar_only_sources[0].source_type == "calendar_only"
    def direct(children, **changed):
        values = dict(source_id="club-feed", uid="meeting@example.invalid",
                      occurrence_id=None, child_ids=children, original_title="Original meeting",
                      start=source.start, end=source.end, location="Meeting place",
                      status="confirmed")
        values.update(changed)
        return calendar_only_activity(config, **values)
    source = activity_from_event(config, config.sources[0].calendar_id, event)
    for children in (("childa",), ("childz",), ("childa", "childz")):
        chosen = direct(children)
        assert chosen.child_ids == children
        assert plan(config, (chosen,), (), source_complete=True,
                    destination_complete=True)[0].operation == "CREATE"
    shared = direct(("childa", "childz"))
    first = action(config, shared, transport)
    event_id = execute_one(config, shared, first, transport, journal,
                           source_complete=True, destination_complete=True)
    assert transport.writes == 1
    assert transport.list_events()[0]["summary"] == "childa & childz – Calendar activity"
    assert transport.list_events()[0]["extendedProperties"]["private"]["original_title"] == "Original meeting"
    assert action(config, shared, transport).operation == "REUSE"
    assert action(config, direct(("childa",)), transport).operation == "UPDATE"
    partial_cancel = direct(("childa",), status="cancelled")
    assert action(config, partial_cancel, transport).reason == "CHILD_BINDING_CONFLICT"
    assert transport.writes == 1
    changed = direct(("childa", "childz"), original_title="Changed meeting",
                     location="New place")
    assert changed.identity == shared.identity
    update = action(config, changed, transport)
    assert update.operation == "UPDATE" and update.event_id == event_id
    execute_one(config, changed, update, transport, journal,
                source_complete=True, destination_complete=True)
    assert transport.writes == 2
    assert action(config, changed, transport).operation == "REUSE"
    cancelled = direct(("childa", "childz"), status="cancelled")
    cancel = action(config, cancelled, transport)
    assert cancel.operation == "CANCEL" and cancel.event_id == event_id
    execute_one(config, cancelled, cancel, transport, journal,
                source_complete=True, destination_complete=True)
    assert transport.writes == 3
    assert action(config, cancelled, transport).operation == "REUSE"
    assert action(config, changed, transport).operation == "HOLD"


def test_calendar_only_identity_conflicts_and_incomplete_read_hold(tmp_path):
    config, source, transport, journal, root, _ = setup(tmp_path)
    raw = json.loads(EXAMPLE.read_text())
    raw["calendar_only_sources"] = [
        {"id": "club-a", "type": "calendar_only", "children": ["childa", "childz"]},
        {"id": "club-b", "type": "calendar_only", "children": ["childa"]},
    ]
    path = root / "calendar-only.json"
    path.write_text(json.dumps(raw)); path.chmod(0o600)
    config = load_config(path)
    def direct(source_id, uid="same@example.invalid", occurrence=None):
        return calendar_only_activity(config, source_id, uid=uid, occurrence_id=occurrence,
            child_ids=("childa",), original_title="Original meeting", start=source.start,
            end=source.end, location=source.location)
    first, second = direct("club-a"), direct("club-b")
    actions = plan(config, (first, second), (), source_complete=True, destination_complete=True)
    assert [item.reason for item in actions] == ["SOURCE_UID_CONFLICT"] * 2
    other_uid = direct("club-b", uid="different@example.invalid")
    assert [item.operation for item in plan(config, (first, other_uid), (),
                source_complete=True, destination_complete=True)] == ["CREATE", "CREATE"]
    google_same_uid = replace(source, ical_uid=first.uid)
    assert [item.reason for item in plan(config, (first, google_same_uid), (),
                source_complete=True, destination_complete=True)] == ["SOURCE_UID_CONFLICT"] * 2
    assert plan(config, (first,), (), source_complete=False,
                destination_complete=True)[0].reason == "INCOMPLETE_READ"
    assert [item.reason for item in plan(config, (first, first), (),
                source_complete=True, destination_complete=True)] == ["SOURCE_DUPLICATE"] * 2
    separate = direct("club-a", occurrence="second")
    assert separate.identity != first.identity
    assert [item.operation for item in plan(config, (first, separate), (),
                source_complete=True, destination_complete=True)] == ["CREATE", "CREATE"]
    with pytest.raises(Hold, match="CALENDAR_ONLY_IDENTITY_UNVERIFIED"):
        calendar_only_activity(config, "club-a", uid="missing-child", occurrence_id=None,
            child_ids=("unknown",), original_title="Meeting", start=source.start,
            end=source.end, location=None)
    assert transport.writes == 0
    raw["calendar_only_sources"].append(raw["calendar_only_sources"][0])
    path.write_text(json.dumps(raw))
    with pytest.raises(Hold, match="FAMILY_CONFIG_INVALID"):
        load_config(path)


def test_unclassified_title_has_verified_identity_and_never_becomes_activity(tmp_path):
    config, source, _, _, _, event = setup(tmp_path)
    other = {**event, "summary": "Samling syntetisk"}
    held = activity_from_event(config, source.calendar_id, other,
                               allow_unclassified=True)
    assert isinstance(held, UnclassifiedSource)
    assert held.reason == "TITLE_UNCLASSIFIED"
    assert held.child_id == source.child_id and held.event_id == source.event_id
    with pytest.raises(Hold, match="^FAMILY_ACTIVITY_UNVERIFIED$"):
        activity_from_event(config, source.calendar_id,
                            {**other, "iCalUID": None}, allow_unclassified=True)


def test_uncertain_dispatch_is_no_retry(tmp_path):
    config, source, transport, journal, _, _ = setup(tmp_path)
    chosen = action(config, source, transport)
    def uncertain(*args):
        transport.writes += 1
        raise RuntimeError("synthetic uncertain result")
    transport.create_once = uncertain
    with pytest.raises(Hold, match="FAMILY_UNCERTAIN_NO_RETRY"):
        execute_one(config, source, chosen, transport, journal,
                    source_complete=True, destination_complete=True)
    assert journal.records(source.identity)[0]["phase"] == "PENDING"
    with pytest.raises(Hold, match="FAMILY_NO_RETRY"):
        execute_one(config, source, chosen, transport, journal,
                    source_complete=True, destination_complete=True)
    assert transport.writes == 1


def test_private_config_and_synthetic_demo_reuse(tmp_path):
    config, source, transport, journal, root, _ = setup(tmp_path)
    assert config.timezone == "Europe/Stockholm"
    assert run_demo(EXAMPLE, root)["action"] == "CREATE"
    assert run_demo(EXAMPLE, root)["action"] == "REUSE"
    unsafe = tmp_path / "unsafe.json"
    unsafe.write_text(EXAMPLE.read_text())
    unsafe.chmod(0o644)
    with pytest.raises(Hold, match="FAMILY_CONFIG_INVALID"):
        load_config(unsafe)
