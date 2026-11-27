"""Family communication language is one installation choice, without copy churn."""

import hashlib
import json
import os
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from family_calendar import (Activity, CalendarOnlySource, _projection,
                             calendar_only_activity, load_config, plan)
from family_calendar_demo import SyntheticCalendar
from family_rsvp import Hold
from v01_integration import load_installation


BASE = Path(__file__).resolve().parents[1]


def source():
    config = load_config(BASE / 'config/examples/family.example.json')
    start = datetime.fromisoformat('2030-12-02T17:00:00+01:00')
    original = 'Samling: Omklädningsrum, kl 16:30\nTa med skor och vattenflaska.'
    item = Activity(config.sources[0].calendar_id, 'source-one', 'uid-one',
        config.sources[0].child_id, 'Original title', 'TRAINING', start,
        start + timedelta(hours=1), 'Original Hall', original)
    return config, item


def owned_copy(config, item):
    return {**_projection(config, item), 'id': 'owned-copy',
            'calendar_id': config.family_calendar_id, 'status': 'confirmed'}


def test_old_installation_defaults_to_english_and_swedish_is_valid(tmp_path):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    path = root / 'installation.json'
    value = json.loads((BASE / 'config/examples/installation.example.json').read_text())
    value.pop('communication_language')
    path.write_text(json.dumps(value))
    os.chmod(path, 0o600)
    assert load_installation(path).communication_language == 'en'
    value['communication_language'] = 'sv'
    path.write_text(json.dumps(value))
    assert load_installation(path).communication_language == 'sv'
    value['communication_language'] = 'fr'
    path.write_text(json.dumps(value))
    try:
        load_installation(path)
    except Hold:
        pass
    else:
        raise AssertionError('unsupported language must HOLD')


def test_english_and_swedish_projection_preserve_original_fields():
    config, item = source()
    english = _projection(config, item)
    swedish = _projection(replace(config, communication_language='sv'), item)
    assert english['summary'].endswith('Training')
    assert 'Meeting time: 16:30' in english['description']
    assert 'Activity start time: 17:00' in english['description']
    assert swedish['summary'].endswith('Träning')
    assert 'Samlingstid: 16:30' in swedish['description']
    assert 'Aktivitetsstart: 17:00' in swedish['description']
    assert 'Samlingsplats: Omklädningsrum.' in swedish['description']
    assert 'Ta med (delvis): skor, vattenflaska' in swedish['description']
    assert swedish['description'].endswith('Ytterligare källinformation behöver granskas.')
    for key in ('start', 'end', 'location', 'attendees', 'extendedProperties'):
        assert english[key] == swedish[key]
    assert item.original_description.startswith('Samling:')
    assert item.activity == 'Original title'


def test_private_english_approval_never_appears_in_swedish():
    config, item = source()
    digest = lambda value: hashlib.sha256(value.encode()).hexdigest()
    line = item.original_description.splitlines()[1]
    config = replace(config, approved_texts=((item.identity,
        digest(item.original_description), digest(line), 'Bring the approved items.'),))
    assert 'Bring the approved items.' in _projection(config, item)['description']
    swedish = _projection(replace(config, communication_language='sv'), item)['description']
    assert 'Bring the approved items.' not in swedish
    assert 'Ta med (delvis)' in swedish


def test_language_change_reuses_owned_google_copy_without_rewriting(tmp_path):
    config, item = source()
    line = item.original_description.splitlines()[1]
    digest = lambda value: hashlib.sha256(value.encode()).hexdigest()
    config = replace(config, approved_texts=((item.identity,
        digest(item.original_description), digest(line), 'Bring the approved items.'),))
    copy = owned_copy(config, item)
    swedish = replace(config, communication_language='sv')
    result = plan(swedish, (item,), (copy,), source_complete=True,
                  destination_complete=True)[0]
    assert (result.operation, result.reason) == ('REUSE', 'LANGUAGE_CHANGE_DEFERRED')
    assert plan(config, (item,), (owned_copy(swedish, item),), source_complete=True,
                destination_complete=True)[0].operation == 'REUSE'
    changed = replace(item, start=item.start + timedelta(hours=1),
                      end=item.end + timedelta(hours=1))
    assert plan(swedish, (changed,), (copy,), source_complete=True,
                destination_complete=True)[0].operation == 'UPDATE'
    assert plan(swedish, (item,), (copy,), source_complete=False,
                destination_complete=True)[0].operation == 'HOLD'
    assert SyntheticCalendar(tmp_path, config.family_calendar_id).writes == 0


def test_language_change_reuses_shared_calendar_only_copy(tmp_path):
    config, item = source()
    direct = CalendarOnlySource('shared-feed', ('child-a', 'child-b'))
    config = replace(config, calendar_only_sources=(direct,))
    shared = calendar_only_activity(config, 'shared-feed', uid='shared-uid',
        occurrence_id=None, child_ids=('child-a', 'child-b'),
        original_title='Original shared title', start=item.start, end=item.end,
        location=item.location, original_description='Unknown practical note.')
    english = _projection(config, shared)
    assert english['summary'].endswith('Calendar activity')
    swedish = replace(config, communication_language='sv')
    desired = _projection(swedish, shared)
    assert desired['summary'].endswith('Kalenderaktivitet')
    assert desired['description'].startswith('Kalenderaktivitet. Ingen OSA efterfrågas.')
    assert desired['extendedProperties'] == english['extendedProperties']
    copy = owned_copy(config, shared)
    result = plan(swedish, (shared,), (copy,), source_complete=True,
                  destination_complete=True)[0]
    assert (result.operation, result.reason) == ('REUSE', 'LANGUAGE_CHANGE_DEFERRED')
    assert SyntheticCalendar(tmp_path, config.family_calendar_id).writes == 0


def test_links_and_untrusted_english_note_follow_language():
    config, item = source()
    item = replace(item, original_description='English: Bring a hat.\nhttps://example.invalid/info')
    english = _projection(config, item)['description']
    swedish = _projection(replace(config, communication_language='sv'), item)['description']
    assert 'Bring a hat.' in english
    assert 'Source link: https://example.invalid/info' in english
    assert 'Bring a hat.' not in swedish
    assert 'Källänk: https://example.invalid/info' in swedish
    assert swedish.endswith('Ytterligare källinformation behöver granskas.')
