"""Narrow English equipment facts from synthetic source descriptions."""
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from family_calendar import Activity, _projection, load_config, plan
from family_calendar_demo import SyntheticCalendar


EXAMPLE = Path(__file__).resolve().parents[1] / 'config/examples/family.example.json'


def fixture():
    config = load_config(EXAMPLE)
    start = datetime.fromisoformat('2030-12-02T17:00:00+01:00')
    source = Activity(config.sources[0].calendar_id, 'event-one', 'uid-one',
        config.sources[0].child_id, 'Original title', 'TRAINING', start,
        start + timedelta(hours=1), 'Original Hall')
    return config, source


@pytest.mark.parametrize(('original', 'expected'), (
    ('Ta med skor och vattenflaska.', 'Bring (partial): shoes, water bottle'),
    ('Medtag kläder och skor för ute.', 'Bring (partial): clothing, shoes'),
    ('Glöm inte kläder efter väder samt benskydd och fotbollsskor.',
     'Equipment mentioned: weather-appropriate clothing, shin guards, football shoes'),
    ('Skor för planen och kläder.', 'Equipment mentioned: clothing, shoes'),
    ('Varma kläder för kvällen.', 'Equipment mentioned: warm clothing'),
))
def test_verified_equipment_words_are_english_but_context_stays_for_review(original, expected):
    config, source = fixture()
    source = replace(source, original_description=original)
    desired = _projection(config, source)
    assert expected in desired['description']
    assert desired['description'].endswith('Additional source details need review.')
    assert original not in desired['description']
    assert source.original_description == original
    assert desired['summary'] == 'child-a – Training'
    assert desired['location'] == 'Original Hall'
    assert desired['start']['dateTime'] == source.start.isoformat()
    assert desired['end']['dateTime'] == source.end.isoformat()


@pytest.mark.parametrize('original', (
    'Ta inte med skor.', 'Ta med något okänt.', 'Skor eller andra saker vid behov.',
))
def test_uncertain_instruction_does_not_claim_bring(original):
    config, source = fixture()
    text = _projection(config, replace(source, original_description=original))['description']
    assert 'Bring (partial):' not in text
    assert text.endswith('Additional source details need review.')


def test_meeting_place_review_does_not_hide_other_safe_details(tmp_path):
    config, source = fixture()
    source = replace(source, original_description=(
        'Samling: utanför sidodörren, kl 16:30\n'
        'Ta med skor och vattenflaska.\n'
        'English: Arrive early.\nDetails: https://example.invalid/info'))
    text = _projection(config, source)['description']
    assert 'Meeting time: 16:30' in text
    assert 'Activity start time: 17:00' in text
    assert 'Bring (partial): shoes, water bottle' in text
    assert 'Arrive early.' in text
    assert 'Source link: https://example.invalid/info' in text
    assert 'Additional source details need review.' in text
    assert 'sidodörren' not in text
    assert plan(config, (source,), (), source_complete=True,
                destination_complete=True)[0].operation == 'CREATE'
    assert SyntheticCalendar(tmp_path, config.family_calendar_id).writes == 0
