"""Synthetic, networkless Family description and gathering checks."""
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from family_calendar import (Activity, CalendarOnlySource, UnclassifiedSource,
                             _projection, activity_from_event,
                             calendar_only_activity, load_config, plan)
from family_calendar_demo import SyntheticCalendar


EXAMPLE = Path(__file__).resolve().parents[1] / 'config/examples/family.example.json'


def source():
    config = load_config(EXAMPLE)
    start = datetime.fromisoformat('2030-12-02T17:00:00+01:00')
    item = Activity(config.sources[0].calendar_id, 'synthetic-one', 'uid-one',
                    config.sources[0].child_id, 'Träning original', 'TRAINING',
                    start, start + timedelta(hours=1), 'Original Hall')
    return config, item


def test_gathering_with_no_exact_relation_stays_out_of_plan(tmp_path):
    config, training = source()
    gathering = activity_from_event(config, training.calendar_id, {
        'id': 'other-id', 'iCalUID': 'other-uid', 'status': 'confirmed',
        'summary': 'Samling vid plan',
        'start': {'dateTime': training.start.isoformat()},
        'end': {'dateTime': training.end.isoformat()},
        'location': 'Other place'}, allow_unclassified=True)
    assert isinstance(gathering, UnclassifiedSource)
    assert gathering.reason == 'TITLE_UNCLASSIFIED'
    actions = plan(config, (training,), (), source_complete=True,
                   destination_complete=True)
    assert len(actions) == 1 and actions[0].source_identity == training.identity
    assert SyntheticCalendar(tmp_path, config.family_calendar_id).writes == 0


def test_explicit_english_note_and_plain_https_link_are_visible():
    config, item = source()
    item = replace(item, original_description=(
        'English: Bring a water bottle to Original Hall.\n'
        'Details: https://example.invalid/info'))
    desired = _projection(config, item)
    assert desired['summary'] == 'child-a – Training'
    assert desired['location'] == 'Original Hall'
    assert desired['start']['dateTime'] == item.start.isoformat()
    assert desired['end']['dateTime'] == item.end.isoformat()
    assert desired['description'] == (
        'Training from a subscribed calendar.\n'
        'Bring a water bottle to Original Hall.\n'
        'Source link: https://example.invalid/info')


def test_unknown_text_and_personal_url_are_not_presented_as_english():
    config, item = source()
    item = replace(item, original_description=(
        'Ta med vatten.\nDetails: https://example.invalid/info?secret=value'))
    desired = _projection(config, item)
    assert desired['description'] == (
        'Training from a subscribed calendar.\n'
        'Additional source details need review.')
    assert item.original_description.startswith('Ta med')


def test_direct_ical_uses_same_narrow_description_projection():
    config, item = source()
    config = replace(config, calendar_only_sources=(
        CalendarOnlySource('direct-source', ('child-a',)),))
    direct = calendar_only_activity(config, 'direct-source', uid='direct-uid',
        occurrence_id=None, child_ids=('child-a',), original_title='Källnamn',
        original_description='English: Meet at Original Hall.\n'
                             'https://example.invalid/event',
        start=item.start, end=item.end, location=item.location)
    desired = _projection(config, direct)
    assert desired['summary'] == 'child-a – Calendar activity'
    assert desired['description'] == (
        'Calendar activity. No RSVP is requested.\n'
        'Meet at Original Hall.\nSource link: https://example.invalid/event')
    assert desired['extendedProperties']['private']['original_title'] == 'Källnamn'
