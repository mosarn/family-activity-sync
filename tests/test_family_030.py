"""Networkless, synthetic meeting clock projection checks."""
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from family_calendar import (Activity, CalendarOnlySource, _projection,
                             calendar_only_activity, load_config, plan)
from family_calendar_demo import SyntheticCalendar


EXAMPLE = Path(__file__).resolve().parents[1] / 'config/examples/family.example.json'


def source():
    config = load_config(EXAMPLE)
    start = datetime.fromisoformat('2030-12-02T17:00:00+01:00')
    item = Activity(config.sources[0].calendar_id, 'one', 'uid-one',
        config.sources[0].child_id, 'Träning original', 'TRAINING', start,
        start + timedelta(hours=1), 'Original Hall')
    return config, item


def test_one_earlier_meeting_clock_is_english_without_moving_event(tmp_path):
    config, item = source()
    item = replace(item, original_description='Samling: kl 16:30\nTa med vatten.')
    desired = _projection(config, item)
    assert desired['description'] == (
        'Training from a subscribed calendar.\nMeeting time: 16:30\n'
        'Activity start time: 17:00\nAdditional source details need review.')
    assert desired['start']['dateTime'] == item.start.isoformat()
    assert desired['end']['dateTime'] == item.end.isoformat()
    assert desired['location'] == item.location
    assert item.original_description == 'Samling: kl 16:30\nTa med vatten.'
    assert plan(config, (item,), (), source_complete=True,
                destination_complete=True)[0].operation == 'CREATE'
    assert SyntheticCalendar(tmp_path, config.family_calendar_id).writes == 0


def test_extra_meeting_place_is_preserved_privately_and_flagged():
    config, item = source()
    item = replace(item, original_description='Samling: utanför sidodörren, kl 16:30')
    description = _projection(config, item)['description']
    assert 'Meeting time: 16:30' in description
    assert 'Activity start time: 17:00' in description
    assert 'Additional source details need review.' in description
    assert 'sidodörren' not in description
    assert 'sidodörren' in item.original_description


@pytest.mark.parametrize('original', (
    'Samling: kl 16:00 eller 16:30',
    'Samling: kl 16:00\nSamling: kl 16:30',
    'Samling: kl 18:00',
    'Samling: kl 25:30',
    'Samling: i morgon kl 16:30 och 17:00',
    'Samling: i morgon kl 16:30',
))
def test_ambiguous_or_later_clock_keeps_review_marker(original):
    config, item = source()
    description = _projection(config, replace(item, original_description=original))['description']
    assert 'Meeting time:' not in description
    assert 'Activity start time:' not in description
    assert description.endswith('Additional source details need review.')


def test_equal_meeting_clock_and_direct_ical_use_same_projection():
    config, item = source()
    item = replace(item, original_description='Samling: kl 17:00')
    assert _projection(config, item)['description'].endswith(
        'Meeting time: 17:00\nActivity start time: 17:00')
    direct_config = replace(config, calendar_only_sources=(
        CalendarOnlySource('direct-source', ('child-a',)),))
    direct = calendar_only_activity(direct_config, 'direct-source', uid='direct',
        occurrence_id=None, child_ids=('child-a',), original_title='Original',
        original_description='Samling: kl 16:30', start=item.start,
        end=item.end, location=item.location)
    desired = _projection(direct_config, direct)
    assert 'Meeting time: 16:30' in desired['description']
    assert desired['start']['dateTime'] == direct.start.isoformat()
    assert desired['end']['dateTime'] == direct.end.isoformat()
