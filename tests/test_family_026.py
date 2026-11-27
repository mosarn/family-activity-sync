"""Offline classification and English Family text, using synthetic names."""
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from family_calendar import (Activity, CalendarOnlySource, UnclassifiedSource, _projection,
                             activity_from_event, calendar_only_activity,
                             load_config, plan)
from family_calendar_demo import SyntheticCalendar
from family_rsvp import Hold


EXAMPLE = Path(__file__).resolve().parents[1] / 'config/examples/family.example.json'


def setup():
    config = load_config(EXAMPLE)
    config = replace(config, sources=(replace(config.sources[0], provider='Svenskalag'),))
    start = datetime.fromisoformat('2030-12-02T17:00:00+01:00')
    event = {'id': 'one', 'iCalUID': 'uid-one', 'status': 'confirmed',
             'summary': 'Inomhusträning group', 'description': 'Original source details',
             'start': {'dateTime': start.isoformat()},
             'end': {'dateTime': (start + timedelta(hours=1)).isoformat()},
             'location': 'Original Hall'}
    return config, event


@pytest.mark.parametrize('title', (
    'Inomhusträning group', 'Utomhusträning group', 'Fotbollsträning group',
    'Teknikträning group', 'Extraträning group', 'Sommarträning group',
    'Helgträning group', 'Lagträning group', 'Kvällsträning group',
))
def test_training_compound_only_when_first_word_ends_with_training(title):
    config, event = setup()
    result = activity_from_event(config, config.sources[0].calendar_id,
                                 {**event, 'summary': title}, allow_unclassified=True)
    assert isinstance(result, Activity) and result.kind == 'TRAINING'


@pytest.mark.parametrize('title', ('Inställd Träning group',
                                   'Fotbollsträning group - inställd!'))
def test_title_cancellation_never_creates_or_cancels(title, tmp_path):
    config, event = setup()
    result = activity_from_event(config, config.sources[0].calendar_id,
                                 {**event, 'summary': title}, allow_unclassified=True)
    assert isinstance(result, UnclassifiedSource)
    assert result.reason == 'CANCELLED_TITLE_UNBOUND'
    with pytest.raises(Hold, match='^FAMILY_ACTIVITY_UNVERIFIED$'):
        activity_from_event(config, config.sources[0].calendar_id,
                            {**event, 'summary': title})
    transport = SyntheticCalendar(tmp_path, config.family_calendar_id)
    assert plan(config, (), tuple(transport.list_events()), source_complete=True,
                destination_complete=True) == ()
    assert transport.writes == 0


def test_gathering_stays_unclassified_and_shared_calendar_not_inferred():
    config, event = setup()
    result = activity_from_event(config, config.sources[0].calendar_id,
                                 {**event, 'summary': 'Samling group'},
                                 allow_unclassified=True)
    assert isinstance(result, UnclassifiedSource) and result.reason == 'TITLE_UNCLASSIFIED'
    shared = replace(config, sources=(config.sources[0],
                     replace(config.sources[0], child_id='other-child')))
    with pytest.raises(Hold, match='^FAMILY_ACTIVITY_UNVERIFIED$'):
        activity_from_event(shared, config.sources[0].calendar_id, event,
                            allow_unclassified=True)


def test_english_projection_preserves_source_name_description_and_place(tmp_path):
    config, event = setup()
    source = activity_from_event(config, config.sources[0].calendar_id, event)
    desired = _projection(config, source)
    assert desired['summary'] == 'child-a – Training'
    assert desired['description'] == (
        'Training from a subscribed calendar.\n'
        'Additional source details need review.')
    assert source.activity == event['summary']
    assert source.original_description == event['description']
    assert desired['location'] == event['location']
    assert event['summary'] not in desired['summary'] + desired['description']
    second = replace(source, event_id='two', ical_uid='uid-two',
                     start=source.start + timedelta(hours=2),
                     end=source.end + timedelta(hours=2))
    actions = plan(config, (source, second), (), source_complete=True,
                   destination_complete=True)
    assert [action.operation for action in actions] == ['CREATE', 'CREATE']
    assert SyntheticCalendar(tmp_path, config.family_calendar_id).writes == 0


def test_calendar_only_text_is_english_with_original_kept():
    config, event = setup()
    config = replace(config, calendar_only_sources=(
        CalendarOnlySource('direct-source', ('child-a',)),))
    start = datetime.fromisoformat(event['start']['dateTime'])
    source = calendar_only_activity(config, 'direct-source', uid='direct-one',
        occurrence_id=None, child_ids=('child-a',), original_title='Källnamn',
        original_description='Källbeskrivning', start=start,
        end=start + timedelta(hours=1), location='Original Hall')
    desired = _projection(config, source)
    assert desired['summary'] == 'child-a – Calendar activity'
    assert desired['description'] == (
        'Calendar activity. No RSVP is requested.\n'
        'Additional source details need review.')
    assert desired['location'] == 'Original Hall'
    assert desired['extendedProperties']['private']['original_title'] == 'Källnamn'
    assert source.original_description == 'Källbeskrivning'
