"""Networkless checks for the isolated Calendar-only acceptance entry."""
import importlib.util
from datetime import datetime
from pathlib import Path

import pytest

from family_rsvp import Hold
from live_runtime import Services


ENTRY = Path(__file__).resolve().parents[1] / 'host-install' / 'v1-readonly-003.py'
SPEC = importlib.util.spec_from_file_location('v1_readonly_003', ENTRY)
PROBE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PROBE)


class Response:
    def __init__(self, value):
        self.value = value

    def execute(self, **kwargs):
        assert kwargs == {'num_retries': 0}
        return self.value


class Calendar:
    def __init__(self, sources, target=None):
        self.sources = sources
        self.target = target if target is not None else {'items': []}
        self.calls = []

    def events(self):
        return self

    def list(self, **kwargs):
        self.calls.append(kwargs['calendarId'])
        if kwargs['calendarId'] == 'family-target@example.invalid':
            return Response(self.target)
        return Response(self.sources.get(kwargs['calendarId'], {'items': []}))

    def insert(self, **kwargs):
        raise AssertionError('Calendar write attempted')

    patch = insert
    delete = insert


def event(name, title):
    return {'id': name, 'iCalUID': name + '@example.invalid',
            'status': 'confirmed', 'summary': title,
            'start': {'dateTime': '2030-11-23T17:00:00+01:00'},
            'end': {'dateTime': '2030-11-23T18:00:00+01:00'},
            'location': 'Synthetic Hall'}


@pytest.fixture
def profile(tmp_path):
    path = tmp_path / 'profile'
    PROBE.scaffold(path)
    return path, *PROBE.validate(path)


def review(profile, calendar, reads=None):
    path, installation, google, family = profile
    return PROBE._review(path, installation, google, family,
        services=Services(None, calendar, None),
        now=datetime.fromisoformat('2030-11-20T06:20:00+01:00'),
        reads_out=reads)


def test_two_complete_sources_and_target_plan_without_writes(profile):
    calendar = Calendar({
        'source-a@example.invalid': {'items': [event('one', 'Training A')]},
        'source-b@example.invalid': {'items': [event('two', 'Training B')]},
    })
    summary, detail = review(profile, calendar)
    assert summary['status'] == 'PASS'
    assert summary['source_reads'] == {'google_calendar': 'complete',
                                      'family_target': 'complete'}
    assert summary['actions']['CREATE'] == 2
    assert summary['actions']['HOLD'] == 0
    assert summary['external_writes'] == 0
    assert len(detail['activities']) == 2
    assert all(row['projection']['summary'] and row['projection']['description']
               for row in detail['activities'])
    assert len(calendar.calls) == 3


def test_uncertain_title_is_hold_without_write(profile):
    calendar = Calendar({
        'source-a@example.invalid': {'items': [event('one', 'Assembly only')]},
        'source-b@example.invalid': {'items': [event('two', 'Training B')]},
    })
    summary, detail = review(profile, calendar)
    assert summary['actions']['HOLD'] == 1
    assert summary['actions']['CREATE'] == 1
    assert summary['unclassified_holds'] == 1
    assert len(detail['unclassified']) == 1
    assert detail['unclassified'][0]['original_title'] == 'Assembly only'
    assert detail['unclassified'][0]['start']['dateTime'].startswith('2030-11-23')
    assert summary['external_writes'] == 0


def test_incomplete_source_is_not_empty_calendar(profile):
    calendar = Calendar({'source-a@example.invalid':
                         {'items': [], 'nextPageToken': 'same'}})
    reads = {}
    with pytest.raises(Hold, match='CALENDAR_READ_INCOMPLETE'):
        review(profile, calendar, reads)
    assert reads == {'google_calendar': 'failed', 'family_target': 'not_started'}


def test_incomplete_target_is_hold(profile):
    calendar = Calendar({}, target={'items': [], 'nextPageToken': 'same'})
    reads = {}
    with pytest.raises(Hold, match='FAMILY_DESTINATION_INCOMPLETE'):
        review(profile, calendar, reads)
    assert reads == {'google_calendar': 'complete', 'family_target': 'not_started'}


def test_one_use_private_journal_and_no_external_write(profile, monkeypatch, capsys):
    path, installation, google, family = profile
    monkeypatch.setattr(PROBE, 'validate', lambda selected, live: (
        installation, google, family))
    monkeypatch.setattr(PROBE, 'load_private_services', lambda *args: Services(
        None, Calendar({}), None))
    PROBE.run(path)
    assert 'READONLY_003_PASS external_writes=0' in capsys.readouterr().out
    result = __import__('json').loads((path / 'journal' / 'result.json').read_text())
    assert result['status'] == 'PASS'
    assert result['external_writes'] == 0
    for name in ('attempt.json', 'private-review.json', 'overview.html', 'result.json'):
        assert (path / 'journal' / name).stat().st_mode & 0o777 == 0o600
    with pytest.raises(Hold, match='ONE_USE_JOURNAL_RESERVED'):
        PROBE.run(path)
