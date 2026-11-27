"""Exact private text approvals affect only their source and original line."""

import hashlib
import json
import os
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from family_calendar import Activity, _projection, load_config, plan, with_approved_texts
from family_rsvp import Hold
from family_calendar_demo import SyntheticCalendar


EXAMPLE = Path(__file__).resolve().parents[1] / 'config/examples/family.example.json'


def sample():
    config = load_config(EXAMPLE)
    start = datetime.fromisoformat('2030-12-02T17:00:00+01:00')
    item = Activity(config.sources[0].calendar_id, 'source-one', 'uid-one',
        config.sources[0].child_id, 'Original title', 'TRAINING', start,
        start + timedelta(hours=1), 'Original Hall', 'Pack shoes and water.')
    return config, item


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def private_config(tmp_path, item, english):
    root = tmp_path / 'private'
    root.mkdir(mode=0o700)
    path = root / 'family-approved-text.json'
    path.write_text(json.dumps({'schema': 1, 'entries': [{
        'source_identity': item.identity,
        'description_sha256': digest(item.original_description),
        'line_sha256': digest(item.original_description),
        'english': english,
    }]}))
    os.chmod(path, 0o600)
    return path


def test_exact_approved_line_without_changing_source_or_calendar_fields(tmp_path):
    config, item = sample()
    config = with_approved_texts(config, private_config(tmp_path, item,
        'Bring shoes and water.'))
    projected = _projection(config, item)
    assert projected['description'] == (
        'Training from a subscribed calendar.\nBring shoes and water.')
    assert projected['start']['dateTime'] == item.start.isoformat()
    assert projected['end']['dateTime'] == item.end.isoformat()
    assert projected['location'] == item.location
    assert item.original_description == 'Pack shoes and water.'
    assert plan(config, (item,), (), source_complete=True,
                destination_complete=True)[0].operation == 'CREATE'
    assert SyntheticCalendar(tmp_path, config.family_calendar_id).writes == 0


def test_different_source_or_changed_description_keeps_review_marker(tmp_path):
    config, item = sample()
    config = with_approved_texts(config, private_config(tmp_path, item,
        'Bring shoes and water.'))
    for other in (replace(item, event_id='different'),
                  replace(item, original_description='Pack shoes and water. Extra note.')):
        text = _projection(config, other)['description']
        assert 'Bring shoes and water.' not in text
        assert text.endswith('Additional source details need review.')


def test_approved_meeting_line_keeps_activity_time_and_other_holds():
    config, item = sample()
    original = 'Samling: vid sidoingången, kl 16:30'
    item = replace(item, original_description=original)
    config = replace(config, approved_texts=((item.identity, digest(original),
        digest(original), 'Meeting time: 16:30. Meeting point: Side entrance.'),))
    projected = _projection(config, item)
    assert projected['description'] == (
        'Training from a subscribed calendar.\n'
        'Meeting time: 16:30. Meeting point: Side entrance.\n'
        'Activity start time: 17:00')
    assert projected['start']['dateTime'] == item.start.isoformat()
    assert projected['location'] == item.location


def test_rejected_or_missing_approval_keeps_review_and_bad_file_holds(tmp_path):
    config, item = sample()
    assert _projection(config, item)['description'].endswith(
        'Additional source details need review.')
    path = private_config(tmp_path, item, 'Bring shoes and water.')
    os.chmod(path, 0o644)
    try:
        with_approved_texts(config, path)
    except Hold:
        pass
    else:
        raise AssertionError('an untrusted approval file must HOLD')
