"""Networkless absence lifecycle for exact owned calendar-only copies."""
from dataclasses import replace
from datetime import datetime, timedelta
import json
from pathlib import Path

import pytest

from direct_ical import read_source
from family_calendar import (AbsenceJournal, FamilyJournal, calendar_only_activity,
                             CalendarOnlySource, execute_one, load_config,
                             observe_absences, plan)
from family_calendar_demo import SyntheticCalendar
from family_rsvp import Hold


EXAMPLE = Path(__file__).resolve().parents[1] / 'config/examples/family.example.json'
NOW = datetime.fromisoformat('2030-11-20T06:20:00+01:00')


def fixture(tmp_path, *, children=('child-a',), start=None):
    raw = json.loads(EXAMPLE.read_text())
    raw['calendar_only_sources'] = [{'id': 'club', 'type': 'calendar_only',
        'children': list(children), 'url': 'https://club.example.invalid/feed.ics'}]
    path = tmp_path / 'family.json'
    path.write_text(json.dumps(raw)); path.chmod(0o600)
    config = load_config(path)
    root = tmp_path / 'private'; root.mkdir(mode=0o700)
    intents = root / 'intents'; intents.mkdir(mode=0o700)
    absences = root / 'absences'; absences.mkdir(mode=0o700)
    transport = SyntheticCalendar(root, config.family_calendar_id)
    family_journal = FamilyJournal(intents)
    absence_journal = AbsenceJournal(absences)
    start = start or datetime.fromisoformat('2030-12-10T17:00:00+01:00')
    source = calendar_only_activity(config, 'club', uid='one@example.invalid',
        occurrence_id=None, child_ids=children, original_title='Session',
        start=start, end=start + timedelta(hours=1), location='Hall')
    action = plan(config, (source,), (), source_complete=True,
                  destination_complete=True)[0]
    execute_one(config, source, action, transport, family_journal,
                source_complete=True, destination_complete=True)
    return config, source, transport, family_journal, absence_journal


def observe(config, sources, transport, family_journal, absence_journal, now,
            *, state='complete', presence=None):
    return observe_absences(config, sources, transport.list_events(),
        {'calendar_only:club': state},
        {'club': tuple(presence if presence is not None else
                       (source.identity for source in sources))},
        absence_journal, family_journal, now=now)


@pytest.mark.parametrize('children', [('child-a',), ('child-a', 'child-c')])
def test_complete_absence_waits_seven_elapsed_days_and_reuses_cancel(children, tmp_path):
    config, source, transport, family_journal, absence_journal = fixture(
        tmp_path, children=children)
    assert observe(config, (), transport, family_journal, absence_journal, NOW) == ()
    assert absence_journal.state(source.identity)['first_absent_at'] == NOW.isoformat()
    almost = NOW + timedelta(days=7) - timedelta(seconds=1)
    assert observe(config, (), transport, family_journal, absence_journal, almost) == ()
    due = observe(config, (), transport, family_journal, absence_journal,
                  NOW + timedelta(days=7))
    assert len(due) == 1 and due[0].identity == source.identity
    assert due[0].child_ids == children and due[0].status == 'cancelled'
    action = plan(config, due, transport.list_events(), source_complete=True,
                  destination_complete=True)[0]
    assert action.operation == 'CANCEL' and action.event_id == transport.list_events()[0]['id']
    execute_one(config, due[0], action, transport, family_journal,
                source_complete=True, destination_complete=True)
    assert transport.list_events()[0]['status'] == 'cancelled'
    assert observe(config, (), transport, family_journal, absence_journal,
                   NOW + timedelta(days=8)) == ()
    assert transport.writes == 2
    assert plan(config, (source,), transport.list_events(), source_complete=True,
                destination_complete=True)[0].reason == 'COPY_CANCELLED_NO_RECREATE'


def test_near_start_cancels_on_first_complete_absence(tmp_path):
    start = NOW + timedelta(days=7)
    config, source, transport, family_journal, absence_journal = fixture(tmp_path, start=start)
    due = observe(config, (), transport, family_journal, absence_journal, NOW)
    assert len(due) == 1 and due[0].identity == source.identity


@pytest.mark.parametrize('state', ['incomplete', 'failed'])
def test_unverified_source_never_advances_absence_or_cancels(state, tmp_path):
    config, source, transport, family_journal, absence_journal = fixture(tmp_path)
    with pytest.raises(Hold, match='^ABSENCE_SOURCE_INCOMPLETE$'):
        observe(config, (), transport, family_journal, absence_journal,
                NOW + timedelta(days=8), state=state)
    assert absence_journal.state(source.identity) is None
    assert transport.writes == 1


@pytest.mark.parametrize('error', [TimeoutError('synthetic timeout'),
                                   OSError('synthetic HTTP failure')])
def test_fetch_failure_at_due_time_cannot_cancel(error, tmp_path):
    config, source, transport, family_journal, absence_journal = fixture(tmp_path)
    assert observe(config, (), transport, family_journal, absence_journal, NOW) == ()
    with pytest.raises(Hold, match='^ICAL_FETCH_INCOMPLETE$'):
        read_source(config, 'club', now=NOW + timedelta(days=7),
            fetcher=lambda _: (_ for _ in ()).throw(error))
    assert absence_journal.state(source.identity)['first_absent_at'] == NOW.isoformat()
    assert transport.list_events()[0]['status'] == 'confirmed'
    assert transport.writes == 1


def test_reappearance_resets_wait_and_never_creates_duplicate(tmp_path):
    config, source, transport, family_journal, absence_journal = fixture(tmp_path)
    assert observe(config, (), transport, family_journal, absence_journal, NOW) == ()
    assert observe(config, (source,), transport, family_journal, absence_journal,
                   NOW + timedelta(days=3)) == ()
    assert absence_journal.state(source.identity)['first_absent_at'] is None
    assert plan(config, (source,), transport.list_events(), source_complete=True,
                destination_complete=True)[0].operation == 'REUSE'
    assert observe(config, (), transport, family_journal, absence_journal,
                   NOW + timedelta(days=4)) == ()
    assert absence_journal.state(source.identity)['first_absent_at'] == (
        NOW + timedelta(days=4)).isoformat()
    assert observe(config, (), transport, family_journal, absence_journal,
                   NOW + timedelta(days=8)) == ()
    assert transport.writes == 1


def test_presence_outside_window_is_not_absence(tmp_path):
    config, source, transport, family_journal, absence_journal = fixture(tmp_path)
    moved = ('\r\n'.join(('BEGIN:VCALENDAR', 'VERSION:2.0',
        'PRODID:-//Synthetic//EN', 'BEGIN:VEVENT', 'UID:one@example.invalid',
        'SUMMARY:Moved outside window', 'DTSTART;TZID=Europe/Stockholm:20310201T170000',
        'DTEND;TZID=Europe/Stockholm:20310201T180000', 'END:VEVENT',
        'END:VCALENDAR', ''))).encode()
    collection = read_source(config, 'club', now=NOW, fetcher=lambda _: moved)
    assert collection.activities == ()
    assert source.identity in collection.present_identities
    assert observe(config, (), transport, family_journal, absence_journal,
                   NOW, presence=collection.present_identities) == ()
    assert absence_journal.state(source.identity) is None


def test_wrong_owner_or_cross_source_uid_holds_without_removal(tmp_path):
    config, source, transport, family_journal, absence_journal = fixture(tmp_path)
    copy = transport.list_events()[0]
    wrong = {**copy, 'id': 'unowned-copy'}
    with pytest.raises(Hold, match='^ABSENCE_COPY_UNVERIFIED$'):
        observe_absences(config, (), (wrong,), {'calendar_only:club':'complete'},
            {'club':()}, absence_journal, family_journal, now=NOW)
    raw = json.loads(EXAMPLE.read_text())
    raw['calendar_only_sources'] = [
        {'id':'club', 'type':'calendar_only', 'children':['child-a'],
         'url':'https://club.example.invalid/feed.ics'},
        {'id':'other', 'type':'calendar_only', 'children':['child-a'],
         'url':'https://other.example.invalid/feed.ics'}]
    path = tmp_path / 'other-family.json'; path.write_text(json.dumps(raw)); path.chmod(0o600)
    other_config = load_config(path)
    other = replace(source, source_id='other')
    with pytest.raises(Hold, match='^ABSENCE_SOURCE_CONFLICT$'):
        observe_absences(other_config, (other,), transport.list_events(),
            {'calendar_only:club':'complete', 'calendar_only:other':'complete'},
            {'club':(), 'other':(other.identity,)}, absence_journal, family_journal, now=NOW)
    assert transport.writes == 1


def test_other_source_copy_and_manual_event_are_untouched(tmp_path):
    config, source, transport, family_journal, absence_journal = fixture(tmp_path)
    manual = {'id':'manual', 'calendar_id':config.family_calendar_id,
              'status':'confirmed', 'summary':'Other activity'}
    copied = transport.list_events()[0]
    assert observe_absences(config, (source,), (copied, manual),
        {'calendar_only:club':'complete'}, {'club':(source.identity,)},
        absence_journal, family_journal, now=NOW) == ()
    assert transport.writes == 1


def test_one_sources_absence_does_not_affect_another_sources_copy(tmp_path):
    config, first, transport, family_journal, absence_journal = fixture(
        tmp_path, start=NOW + timedelta(days=5))
    config = replace(config, calendar_only_sources=(*config.calendar_only_sources,
        CalendarOnlySource('other', ('child-a',),
                           url='https://other.example.invalid/feed.ics')))
    other = replace(first, source_id='other', uid='other@example.invalid')
    action = plan(config, (other,), transport.list_events(), source_complete=True,
                  destination_complete=True)[0]
    assert action.operation == 'CREATE'
    execute_one(config, other, action, transport, family_journal,
                source_complete=True, destination_complete=True)
    due = observe_absences(config, (other,), transport.list_events(),
        {'calendar_only:club':'complete', 'calendar_only:other':'complete'},
        {'club':(), 'other':(other.identity,)}, absence_journal, family_journal,
        now=NOW)
    assert len(due) == 1 and due[0].identity == first.identity
    assert absence_journal.state(other.identity) is None
    assert transport.writes == 2
