"""Networkless collection of Google and direct calendar-only sources."""
from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from direct_ical import Collection, read_source
from family_calendar import (AbsenceJournal, CalendarOnlyActivity, FamilyJournal,
                             _projection, execute_one, load_config,
                             observe_absences, plan)
from family_calendar_demo import SyntheticCalendar
from family_rsvp import Hold
from v01_integration import collect_sources


EXAMPLES = Path(__file__).resolve().parents[1] / 'config/examples'
NOW = datetime.fromisoformat('2030-11-20T06:20:00+01:00')


def config(tmp_path):
    raw = json.loads((EXAMPLES / 'family.example.json').read_text())
    raw['calendar_only_sources'] = [{'id': 'club', 'type': 'calendar_only',
        'children': ['child-a', 'child-c'],
        'url': 'https://club.example.invalid/feed.ics'}]
    path = tmp_path / 'family.json'
    path.write_text(json.dumps(raw)); path.chmod(0o600)
    return load_config(path)


def feed(*, title='Original session', status='CONFIRMED', uid='direct@example.invalid'):
    return ('\r\n'.join(('BEGIN:VCALENDAR', 'VERSION:2.0',
        'PRODID:-//Synthetic collection//EN', 'BEGIN:VEVENT', 'UID:' + uid,
        'SUMMARY:' + title, 'DTSTART;TZID=Europe/Stockholm:20301123T170000',
        'DTEND;TZID=Europe/Stockholm:20301123T180000', 'LOCATION:Example hall',
        'STATUS:' + status, 'END:VEVENT', 'END:VCALENDAR', ''))).encode()


def google_event(*, uid='google@example.invalid'):
    return {'calendar_id':'subscribed-team@example.invalid',
        'event_id':'google-event-1', 'ical_uid':uid, 'status':'confirmed',
        'summary':'Träning Example hall',
        'start':{'dateTime':'2030-11-23T17:00:00+01:00'},
        'end':{'dateTime':'2030-11-23T18:00:00+01:00'},
        'location':'Example hall'}


def collect(family, payload, *, rows=(), states=None, presence=None, reader=None):
    google = object()
    direct = reader or (lambda cfg, source_id, *, now:
        read_source(cfg, source_id, now=now, fetcher=lambda source: payload))
    with patch('v01_integration.read_gmail', return_value=()), \
         patch('v01_integration.read_calendars', return_value=rows):
        return collect_sources(None, None, google, family, None, None, now=NOW,
            authenticated_message=lambda *args: False, provider_inspection=False,
            source_reads_out=states, direct_presence_out=presence,
            direct_reader=direct)


def copy_for(family, source, event_id):
    return {'id': event_id, 'calendar_id': family.family_calendar_id,
            'status': 'confirmed', **_projection(family, source)}


def test_direct_and_google_are_collected_and_planned_independently(tmp_path):
    family = config(tmp_path)
    states = {}
    invitations, sources = collect(family, feed(), rows=(google_event(),), states=states)
    assert invitations == ()
    assert len(sources) == 2
    assert states == {'google_calendar': 'complete', 'calendar_only:club': 'complete'}
    direct = next(source for source in sources if isinstance(source, CalendarOnlyActivity))
    google = next(source for source in sources if source is not direct)
    assert direct.child_ids == ('child-a', 'child-c')
    assert [action.operation for action in plan(family, sources, (),
        source_complete=True, destination_complete=True)] == ['CREATE', 'CREATE']
    copies = (copy_for(family, google, 'google-copy'), copy_for(family, direct, 'direct-copy'))
    assert [action.operation for action in plan(family, sources, copies,
        source_complete=True, destination_complete=True)] == ['REUSE', 'REUSE']
    _, changed = collect(family, feed(title='Changed session'), rows=(google_event(),))
    assert [action.operation for action in plan(family, changed, copies,
        source_complete=True, destination_complete=True)] == ['REUSE', 'UPDATE']
    _, cancelled = collect(family, feed(status='CANCELLED'), rows=(google_event(),))
    assert [action.operation for action in plan(family, cancelled, copies,
        source_complete=True, destination_complete=True)] == ['REUSE', 'CANCEL']


def test_same_uid_across_google_and_direct_holds_without_title_merging(tmp_path):
    family = config(tmp_path)
    _, sources = collect(family, feed(), rows=(google_event(uid='direct@example.invalid'),))
    assert [action.reason for action in plan(family, sources, (),
        source_complete=True, destination_complete=True)] == ['SOURCE_UID_CONFLICT'] * 2
    _, separate = collect(family, feed(), rows=(google_event(),))
    assert [action.operation for action in plan(family, separate, (),
        source_complete=True, destination_complete=True)] == ['CREATE', 'CREATE']


def test_google_overlap_holds_all_direct_occurrences_of_same_uid(tmp_path):
    family = config(tmp_path)
    recurring = feed().replace(b'STATUS:CONFIRMED',
        b'RRULE:FREQ=WEEKLY;COUNT=2\r\nSTATUS:CONFIRMED')
    _, sources = collect(family, recurring,
        rows=(google_event(uid='direct@example.invalid'),))
    assert len(sources) == 3
    assert [action.reason for action in plan(family, sources, (),
        source_complete=True, destination_complete=True)] == ['SOURCE_UID_CONFLICT'] * 3


def test_incomplete_and_failed_source_never_become_empty_calendar(tmp_path):
    family = config(tmp_path)
    states = {}
    with pytest.raises(Hold, match='^FAMILY_SOURCE_INCOMPLETE$'):
        collect(family, b'', states=states,
                reader=lambda *args, **kwargs: Collection((), complete=False))
    assert states == {'google_calendar': 'complete', 'calendar_only:club': 'incomplete'}
    states.clear()
    with pytest.raises(Hold, match='^ICAL_FETCH_INCOMPLETE$'):
        collect(family, b'', states=states,
                reader=lambda *args, **kwargs: (_ for _ in ()).throw(
                    Hold('ICAL_FETCH_INCOMPLETE')))
    assert states == {'google_calendar': 'complete', 'calendar_only:club': 'failed'}
    states.clear()
    with pytest.raises(Hold, match='^ICAL_CALENDAR_INVALID$'):
        collect(family, b'bad ICS', states=states)
    assert states == {'google_calendar': 'complete', 'calendar_only:club': 'incomplete'}


def test_same_https_feed_cannot_be_bound_twice(tmp_path):
    raw = json.loads((EXAMPLES / 'family.example.json').read_text())
    raw['calendar_only_sources'] = [
        {'id': name, 'type': 'calendar_only', 'children': [child],
         'url': 'https://club.example.invalid/feed.ics'}
        for name, child in (('first', 'child-a'), ('second', 'child-c'))]
    path = tmp_path / 'family.json'
    path.write_text(json.dumps(raw)); path.chmod(0o600)
    with pytest.raises(Hold, match='^FAMILY_CONFIG_INVALID$'):
        load_config(path)


def test_mixed_family_acceptance_create_reuse_absence_cancel(tmp_path):
    family = config(tmp_path)
    state_root = tmp_path / 'state'; state_root.mkdir(mode=0o700)
    intents = state_root / 'intents'; intents.mkdir(mode=0o700)
    absences = state_root / 'absences'; absences.mkdir(mode=0o700)
    transport = SyntheticCalendar(state_root, family.family_calendar_id)
    family_journal = FamilyJournal(intents)
    absence_journal = AbsenceJournal(absences)
    states, presence = {}, {}
    _, sources = collect(family, feed(), rows=(google_event(),),
                         states=states, presence=presence)
    assert states == {'google_calendar':'complete', 'calendar_only:club':'complete'}
    assert len(presence['club']) == 1
    actions = plan(family, sources, transport.list_events(),
                   source_complete=True, destination_complete=True)
    assert [action.operation for action in actions] == ['CREATE', 'CREATE']
    for source, action in zip(sources, actions):
        execute_one(family, source, action, transport, family_journal,
                    source_complete=True, destination_complete=True)
    assert len(transport.list_events()) == 2
    _, same = collect(family, feed(), rows=(google_event(),))
    assert [action.operation for action in plan(family, same, transport.list_events(),
        source_complete=True, destination_complete=True)] == ['REUSE', 'REUSE']

    states, presence = {}, {}
    with pytest.raises(Hold, match='^FAMILY_SOURCE_INCOMPLETE$'):
        collect(family, b'', rows=(google_event(),), states=states, presence=presence,
            reader=lambda *args, **kwargs: Collection((), complete=False))
    assert states['calendar_only:club'] == 'incomplete'
    assert all(copy['status'] == 'confirmed' for copy in transport.list_events())

    empty_feed = ('\r\n'.join(('BEGIN:VCALENDAR', 'VERSION:2.0',
        'PRODID:-//Synthetic collection//EN', 'END:VCALENDAR', ''))).encode()
    states, presence = {}, {}
    _, google_only = collect(family, empty_feed, rows=(google_event(),),
                             states=states, presence=presence)
    assert states['calendar_only:club'] == 'complete' and presence['club'] == ()
    due = observe_absences(family, google_only, transport.list_events(), states,
        presence, absence_journal, family_journal, now=NOW)
    assert len(due) == 1 and due[0].child_ids == ('child-a', 'child-c')
    actions = plan(family, (*google_only, *due), transport.list_events(),
                   source_complete=True, destination_complete=True)
    assert [action.operation for action in actions] == ['REUSE', 'CANCEL']
    execute_one(family, due[0], actions[1], transport, family_journal,
                source_complete=True, destination_complete=True)
    assert sorted(copy['status'] for copy in transport.list_events()) == [
        'cancelled', 'confirmed']
    assert observe_absences(family, google_only, transport.list_events(), states,
        presence, absence_journal, family_journal, now=NOW) == ()
    assert len(transport.list_events()) == 2 and transport.writes == 3


@pytest.mark.parametrize('filtered', ['unbound', 'zero'])
def test_filtered_owned_event_cannot_trigger_absence(tmp_path, filtered):
    family = config(tmp_path)
    family = replace(family,
        calendar_only_sources=(replace(
            family.calendar_only_sources[0],
            category_children=(('club', ('child-a',)),)),))
    state_root = tmp_path / 'state'; state_root.mkdir(mode=0o700)
    intents = state_root / 'intents'; intents.mkdir(mode=0o700)
    absences = state_root / 'absences'; absences.mkdir(mode=0o700)
    transport = SyntheticCalendar(state_root, family.family_calendar_id)
    family_journal = FamilyJournal(intents)
    absence_journal = AbsenceJournal(absences)
    initial = feed().replace(b'STATUS:CONFIRMED', b'CATEGORIES:Club\r\nSTATUS:CONFIRMED')
    states, presence = {}, {}
    _, sources = collect(family, initial, states=states, presence=presence)
    assert len(sources) == 1
    action = plan(family, sources, (), source_complete=True,
                  destination_complete=True)[0]
    execute_one(family, sources[0], action, transport, family_journal,
                source_complete=True, destination_complete=True)
    changed = (initial.replace(b'CATEGORIES:Club', b'CATEGORIES:Other')
               if filtered == 'unbound' else initial.replace(
                   b'20301123T180000', b'20301123T170000'))
    states, presence = {}, {}
    _, activities = collect(family, changed, states=states, presence=presence)
    assert activities == () and states['calendar_only:club'] == 'complete'
    assert presence['club'] == (sources[0].identity,)
    assert observe_absences(family, activities, transport.list_events(), states,
        presence, absence_journal, family_journal, now=NOW) == ()
    assert absence_journal.state(sources[0].identity) is None
    assert transport.writes == 1
