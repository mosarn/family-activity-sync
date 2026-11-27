"""Exact meeting-place wording and unresolved practical context."""
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from family_calendar import Activity, _projection, load_config, plan
from family_calendar_demo import SyntheticCalendar


EXAMPLE = Path(__file__).resolve().parents[1] / 'config/examples/family.example.json'


def fixture():
    config = load_config(EXAMPLE)
    start = datetime.fromisoformat('2030-12-02T17:00:00+01:00')
    item = Activity(config.sources[0].calendar_id, 'source-one', 'uid-one',
        config.sources[0].child_id, 'Original source title', 'TRAINING', start,
        start + timedelta(hours=1), 'Original Hall')
    return config, item


def test_exact_changing_room_is_english_and_event_fields_stay_original(tmp_path):
    config, item = fixture()
    item = replace(item, original_description='Samling: Omklädningsrum, kl 16:30')
    projected = _projection(config, item)
    assert projected['description'] == (
        'Training from a subscribed calendar.\nMeeting time: 16:30\n'
        'Activity start time: 17:00\nMeeting instructions: Changing room.')
    assert projected['start']['dateTime'] == item.start.isoformat()
    assert projected['end']['dateTime'] == item.end.isoformat()
    assert projected['location'] == item.location
    assert item.original_description == 'Samling: Omklädningsrum, kl 16:30'
    assert plan(config, (item,), (), source_complete=True,
                destination_complete=True)[0].operation == 'CREATE'
    assert SyntheticCalendar(tmp_path, config.family_calendar_id).writes == 0


def test_other_place_phrase_is_not_claimed_as_translated():
    config, item = fixture()
    item = replace(item, original_description='Samling: på läktaren i hallen, kl 16:30')
    description = _projection(config, item)['description']
    assert 'Meeting time: 16:30' in description
    assert 'Meeting instructions:' not in description
    assert description.endswith('Additional source details need review.')
    assert item.location == 'Original Hall'


def test_practical_items_remain_explicitly_partial():
    config, item = fixture()
    item = replace(item, original_description='Ta med skor, vattenflaska och annat.')
    description = _projection(config, item)['description']
    assert 'Bring (partial): shoes, water bottle' in description
    assert description.endswith('Additional source details need review.')
    assert 'annat' not in description
