"""Networkless direct iCalendar cases for the calendar-only Family model."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from direct_ical import read_source
from family_calendar import CalendarOnlySource, load_config, plan
from family_rsvp import Hold


EXAMPLE = Path(__file__).resolve().parents[1] / 'config/examples/family.example.json'
NOW = datetime.fromisoformat('2026-11-20T10:00:00+01:00')
URL = 'https://club.example.invalid/calendar.ics'


def config(*, children=('childa', 'childz'), category_children=()):
    base = load_config(EXAMPLE)
    source = CalendarOnlySource('club', children, url=URL,
                                category_children=category_children)
    return replace(base, calendar_only_sources=(source,))


def event(uid='one@example.invalid', *, title='Original activity',
          start='20261125T170000', end='20261125T180000', extra=()):
    return '\r\n'.join(('BEGIN:VEVENT', 'UID:' + uid, 'SUMMARY:' + title,
                         'DTSTART;TZID=Europe/Stockholm:' + start,
                         'DTEND;TZID=Europe/Stockholm:' + end,
                         *extra, 'END:VEVENT'))


def feed(*events):
    return ('\r\n'.join(('BEGIN:VCALENDAR', 'VERSION:2.0',
                         'PRODID:-//Synthetic test//EN', *events,
                         'END:VCALENDAR', ''))).encode()


def read(payload, cfg=None):
    return read_source(cfg or config(), 'club', now=NOW, fetcher=lambda source: payload)


def test_single_shared_and_stable_identity_without_writes():
    cfg = config(children=('childa',))
    payload = feed(event('childa@example.invalid', extra=(
        'LOCATION:Scout hut', 'DESCRIPTION:Bring a lamp')))
    collection = read(payload, cfg)
    assert collection.complete is True
    by_uid = {item.uid: item for item in collection.activities}
    assert len(by_uid) == 1
    assert by_uid['childa@example.invalid'].child_ids == ('childa',)
    assert by_uid['childa@example.invalid'].location == 'Scout hut'
    assert by_uid['childa@example.invalid'].original_description == 'Bring a lamp'
    assert read(payload, cfg).activities == collection.activities
    assert [action.operation for action in plan(cfg, collection.activities, (),
            source_complete=True, destination_complete=True)] == ['CREATE']
    shared = read(payload, config()).activities[0]
    assert shared.child_ids == ('childa', 'childz')
    assert read(payload, config(children=('childz',))).activities[0].child_ids == ('childz',)
    other = replace(cfg, calendar_only_sources=(replace(cfg.calendar_only_sources[0],
                    source_id='other'),))
    assert read_source(other, 'other', now=NOW,
        fetcher=lambda source: payload).activities[0].identity != collection.activities[0].identity


def test_exact_categories_bind_individual_and_shared_children():
    cfg = config(category_children=(('spårare', ('childa',)),
                                    ('äventyrare', ('childz',))))
    rows = read(feed(
        event('childa@example.invalid', extra=('CATEGORIES:Spårare',)),
        event('childz@example.invalid', extra=('CATEGORIES:Äventyrare',)),
        event('shared@example.invalid', extra=('CATEGORIES:Spårare,Äventyrare',))), cfg).activities
    assert {row.uid: row.child_ids for row in rows} == {
        'childa@example.invalid': ('childa',),
        'childz@example.invalid': ('childz',),
        'shared@example.invalid': ('childa', 'childz')}
    assert len({row.identity for row in rows}) == 3
    extra = read(feed(event(extra=('CATEGORIES:Spårare,Unknown',))), cfg)
    assert extra.complete and extra.activities[0].child_ids == ('childa',)
    unrelated = read(feed(event(extra=('CATEGORIES:Unknown',))), cfg)
    assert unrelated.activities == ()
    assert unrelated.present_identities == (extra.activities[0].identity,)
    shared = read(feed(event(extra=(
        'CATEGORIES:Spårare,Familjescouting,Äventyrare',))), cfg)
    assert shared.activities[0].child_ids == ('childa', 'childz')
    with pytest.raises(Hold, match='^ICAL_CHILD_UNVERIFIED$'):
        read(feed(event()), cfg)


def test_zero_duration_is_nonactionable_but_present():
    cfg = config(category_children=(('spårare', ('childa',)),))
    original = read(feed(event(extra=('CATEGORIES:Spårare',))), cfg).activities[0]
    zero = read(feed(event(end='20261125T170000', extra=(
        'CATEGORIES:Spårare',))), cfg)
    assert zero.complete and zero.activities == ()
    assert zero.present_identities == (original.identity,)
    with pytest.raises(Hold, match='^ICAL_TIME_UNVERIFIED$'):
        read(feed(event(end='20261125T160000', extra=(
            'CATEGORIES:Spårare',))), cfg)


def test_weekly_recurrence_exdate_override_and_cancelled_occurrence():
    master = event('weekly@example.invalid', start='20261120T170000', end='20261120T180000',
        extra=('RRULE:FREQ=WEEKLY;COUNT=4;BYDAY=FR',
               'EXDATE;TZID=Europe/Stockholm:20261127T170000'))
    override = '\r\n'.join(('BEGIN:VEVENT', 'UID:weekly@example.invalid',
        'RECURRENCE-ID;TZID=Europe/Stockholm:20261204T170000',
        'DTSTART;TZID=Europe/Stockholm:20261205T180000',
        'DTEND;TZID=Europe/Stockholm:20261205T190000',
        'SUMMARY:Moved activity', 'END:VEVENT'))
    cancelled = '\r\n'.join(('BEGIN:VEVENT', 'UID:weekly@example.invalid',
        'RECURRENCE-ID;TZID=Europe/Stockholm:20261211T170000',
        'STATUS:CANCELLED', 'END:VEVENT'))
    activities = read(feed(master, override, cancelled)).activities
    assert len(activities) == 3
    assert [item.status for item in activities] == ['confirmed', 'confirmed', 'cancelled']
    assert activities[1].start.isoformat() == '2026-12-05T18:00:00+01:00'
    assert activities[1].original_title == 'Moved activity'
    assert all(item.occurrence_id for item in activities)
    first = activities[0]
    revised_master = master.replace('SUMMARY:Original activity', 'SUMMARY:Renamed activity')
    assert read(feed(revised_master, override, cancelled)).activities[0].identity == first.identity


def test_all_day_and_utc_timezone_are_kept():
    all_day = '\r\n'.join(('BEGIN:VEVENT', 'UID:allday@example.invalid',
        'SUMMARY:School day', 'DTSTART;VALUE=DATE:20261125',
        'DTEND;VALUE=DATE:20261126', 'END:VEVENT'))
    utc = '\r\n'.join(('BEGIN:VEVENT', 'UID:utc@example.invalid',
        'SUMMARY:UTC event', 'DTSTART:20261125T160000Z',
        'DTEND:20261125T170000Z', 'END:VEVENT'))
    result = read(feed(all_day, utc)).activities
    assert result[0].start.isoformat() == '2026-11-25T00:00:00+01:00'
    assert result[0].end.isoformat() == '2026-11-26T00:00:00+01:00'
    assert result[1].start.isoformat() == '2026-11-25T16:00:00+00:00'


def test_weekly_london_timezone_keeps_local_wall_time_across_dst():
    london = '\r\n'.join(('BEGIN:VEVENT', 'UID:london@example.invalid',
        'SUMMARY:London activity', 'DTSTART;TZID=Europe/London:20261023T170000',
        'DTEND;TZID=Europe/London:20261023T180000',
        'RRULE:FREQ=WEEKLY;COUNT=8', 'END:VEVENT'))
    cfg = config()
    october = datetime.fromisoformat('2026-10-23T10:00:00+02:00')
    activities = read_source(cfg, 'club', now=october,
                             fetcher=lambda source: feed(london)).activities
    assert len(activities) == 8
    assert activities[0].start.isoformat() == '2026-10-23T17:00:00+01:00'
    assert activities[1].start.isoformat() == '2026-10-30T17:00:00+00:00'


def test_daily_and_monthly_recurrence_in_window():
    daily = event('daily@example.invalid', start='20261120T170000', end='20261120T180000',
                  extra=('RRULE:FREQ=DAILY;COUNT=3',))
    monthly = event('monthly@example.invalid', start='20261120T170000', end='20261120T180000',
                    extra=('RRULE:FREQ=MONTHLY;COUNT=3',))
    activities = read(feed(daily, monthly)).activities
    assert len([a for a in activities if a.uid == 'daily@example.invalid']) == 3
    assert len([a for a in activities if a.uid == 'monthly@example.invalid']) == 2


def test_date_until_includes_its_last_day():
    daily = event(start='20261120T170000', end='20261120T180000',
                  extra=('RRULE:FREQ=DAILY;UNTIL=20261122',))
    activities = read(feed(daily)).activities
    assert [item.start.date().isoformat() for item in activities] == [
        '2026-11-20', '2026-11-21', '2026-11-22']


def test_override_with_unsupported_recurrence_change_holds():
    master = event(start='20261120T170000', end='20261120T180000',
                   extra=('RRULE:FREQ=WEEKLY;COUNT=2',))
    override = '\r\n'.join(('BEGIN:VEVENT', 'UID:one@example.invalid',
        'RECURRENCE-ID;TZID=Europe/Stockholm:20261127T170000',
        'RRULE:FREQ=DAILY;COUNT=2', 'END:VEVENT'))
    with pytest.raises(Hold, match='^ICAL_RECURRENCE_UNSUPPORTED$'):
        read(feed(master, override))


def test_changed_and_cancelled_single_event_preserve_identity():
    original = read(feed(event())).activities[0]
    changed = read(feed(event(title='Changed activity', extra=('LOCATION:New hall',)))).activities[0]
    cancelled = read(feed(event(extra=('STATUS:CANCELLED',)))).activities[0]
    assert original.identity == changed.identity == cancelled.identity
    assert changed.original_title == 'Changed activity'
    assert cancelled.status == 'cancelled'


@pytest.mark.parametrize('payload', [
    b'', b'BEGIN:VCALENDAR\r\nBEGIN:VEVENT',
    feed(event().replace('UID:one@example.invalid\r\n', '')),
    feed(event(extra=('RRULE:FREQ=SECONDLY;COUNT=2',))),
    feed(event(extra=('RRULE:FREQ=DAILY;COUNT=2', 'RDATE:20261126T170000Z'))),
    feed(event(start='20261025T023000', end='20261025T040000')),
])
def test_incomplete_or_unsupported_feed_holds_entire_source(payload):
    with pytest.raises(Hold):
        read(payload)


def test_fetch_error_and_timeout_are_not_empty_feeds():
    for error in (TimeoutError('synthetic timeout'), OSError('synthetic HTTP 503')):
        with pytest.raises(Hold, match='^ICAL_FETCH_INCOMPLETE$'):
            read_source(config(), 'club', now=NOW,
                        fetcher=lambda source: (_ for _ in ()).throw(error))


def test_http_response_must_be_successful_https_same_host():
    from direct_ical import _fetch
    class Response:
        status = 503
        url = URL
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, amount): return feed(event())
    with patch('direct_ical.urlopen', return_value=Response()):
        with pytest.raises(Hold, match='^ICAL_FETCH_INCOMPLETE$'):
            _fetch(config().calendar_only_sources[0])
    class Redirect(Response):
        status = 200
        url = 'https://other.example.invalid/calendar.ics'
    with patch('direct_ical.urlopen', return_value=Redirect()):
        with pytest.raises(Hold, match='^ICAL_FETCH_INCOMPLETE$'):
            _fetch(config().calendar_only_sources[0])


def test_source_config_requires_https_and_explicit_children(tmp_path):
    raw = json.loads(EXAMPLE.read_text())
    raw['calendar_only_sources'] = [{'id': 'club-feed', 'type': 'calendar_only',
                                    'children': ['child-a']}]
    row = raw['calendar_only_sources'][0]
    row['url'] = 'http://club.example.invalid/calendar.ics'
    path = tmp_path / 'family.json'
    path.write_text(json.dumps(raw)); path.chmod(0o600)
    with pytest.raises(Hold, match='FAMILY_CONFIG_INVALID'):
        load_config(path)
    row['url'] = URL
    row['category_children'] = {'Spårare': ['child-a']}
    path.write_text(json.dumps(raw))
    assert load_config(path).calendar_only_sources[0].category_children == (
        ('spårare', ('child-a',)),)
    row['category_children'] = {'Spårare': ['unknown-child']}
    path.write_text(json.dumps(raw))
    with pytest.raises(Hold, match='FAMILY_CONFIG_INVALID'):
        load_config(path)
