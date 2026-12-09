"""One synthetic preview-to-Calendar chain with separate fake read/write roles."""
import json
import os
import socket
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from family_calendar import FamilyJournal, _projection, activity_from_event, load_config
from family_calendar_writer import load_config as load_policy, run_once
from family_rsvp import Hold, Invitation, Journal as RsvpJournal
from v01_integration import load_installation


ROOT = Path(__file__).resolve().parents[1]
NOW = datetime.fromisoformat('2026-12-02T09:00:00+01:00')


class Calendar:
    def __init__(self, calendar_id):
        self.calendar_id = calendar_id
        self.events = {}
        self.reader = object()
        self.writer = object()
        self.reads = 0
        self.writes = 0
        self.bad_readback = False
        self.changed_owner = False

    def list_events(self):
        self.reads += 1
        return tuple(self.events.values())

    def get_exact(self, event_id):
        self.reads += 1
        if self.bad_readback:
            raise TimeoutError('synthetic reader unavailable')
        value = self.events.get(event_id)
        if self.changed_owner and value:
            return {**value, 'extendedProperties': {'private': {'marker': 'other'}}}
        return value

    def create_once(self, event_id, payload):
        assert event_id not in self.events
        self.writes += 1
        self.events[event_id] = {'id': event_id, 'etag': 'etag-1',
            'calendar_id': self.calendar_id, 'status': 'confirmed', **payload}

    def update_exact(self, event_id, etag, payload):
        assert self.events[event_id]['etag'] == etag
        self.writes += 1
        self.events[event_id] = {**self.events[event_id], **payload, 'etag': 'etag-2'}

    def cancel_exact(self, event_id, etag):
        raise AssertionError('CANCEL_BLOCKED')


def fixture(tmp_path):
    private = tmp_path / 'private'
    private.mkdir(mode=0o700)
    config_dir = private / 'config'
    config_dir.mkdir(mode=0o700)
    for name in ('family', 'calendar-writer', 'installation'):
        path = config_dir / (name + '.json')
        path.write_bytes((ROOT / 'config/examples' / (name + '.example.json')).read_bytes())
        path.chmod(0o600)
    family = load_config(config_dir / 'family.json')
    installation = replace(load_installation(config_dir / 'installation.json'),
        mode='active', writes={'gmail_send': False, 'provider_save': False,
                               'calendar_write': True})
    policy_path = config_dir / 'calendar-writer.json'
    policy = load_policy(policy_path)
    event = {'id': 'synthetic-source-event', 'iCalUID': 'synthetic-uid@example.invalid',
        'status': 'confirmed', 'summary': 'Träning i Exempelhallen',
        'start': {'dateTime': '2026-12-02T17:00:00+01:00'},
        'end': {'dateTime': '2026-12-02T18:00:00+01:00'},
        'location': 'Exempelhallen'}
    source = activity_from_event(family, family.sources[0].calendar_id, event)
    journal_root = private / 'journal'
    journal_root.mkdir(mode=0o700)
    journal = FamilyJournal(journal_root)
    calendar = Calendar(family.family_calendar_id)
    return private, family, policy, source, journal, calendar, installation


def preview(private, family, source, action):
    root = private / ('preview-' + action.lower())
    root.mkdir(mode=0o700, exist_ok=True)
    result = root / 'result.json'
    result.write_text(json.dumps({'status': 'PASS', 'external_writes': 0,
        'source_reads': {'family': 'complete', 'target': 'complete'}}))
    result.chmod(0o600)
    os.utime(result, (NOW.timestamp(), NOW.timestamp()))
    review = root / 'private-review.json'
    review.write_text(json.dumps({'activities': [{
        'source_identity': source.identity, 'source_uid': source.ical_uid,
        'action': action, 'projection': _projection(family, source)}]}))
    review.chmod(0o600)
    return root


def observation(source, invitations=()):
    return lambda: {'sources': (source,), 'source_complete': True,
        'official_invitations': tuple(invitations), 'official_complete': True,
        'observed_at': NOW}


def test_preview_create_update_reuse_ownership_and_no_retry(tmp_path):
    private, family, off, source, journal, calendar, installation = fixture(tmp_path)
    first = preview(private, family, source, 'CREATE')
    with patch.object(socket, 'socket', side_effect=AssertionError('NETWORK_BLOCKED')):
        with pytest.raises(Hold, match='CALENDAR_WRITER_DISABLED_OR_CONFIG_MISMATCH'):
            run_once(off, first, family, source.identity, observation(source), calendar,
                     journal, installation=installation, now=NOW, authorized=True)
        assert calendar.writes == 0
        off = {**off, 'enabled': True}
        stale = observation(source)()
        stale['observed_at'] = NOW - timedelta(minutes=6)
        with pytest.raises(Hold, match='CALENDAR_SOURCE_OR_OSA_INCOMPLETE'):
            run_once(off, first, family, source.identity, lambda: stale, calendar,
                journal, installation=installation, now=NOW, authorized=True)
        assert calendar.writes == 0
        with pytest.raises(Hold, match='CALENDAR_WRITER_DISABLED_OR_CONFIG_MISMATCH'):
            run_once(off, first, family, source.identity, observation(source), calendar,
                journal, installation=replace(installation, writes={
                    **installation.writes, 'calendar_write': False}), now=NOW,
                authorized=True)
        assert calendar.writes == 0
        result = run_once(off, first, family, source.identity, observation(source),
                          calendar, journal, installation=installation, now=NOW, authorized=True)
        assert result['operation'] == 'CREATE' and result['writes'] == 1
        assert journal.committed_create(source.identity)['readback'] == 'VERIFIED_COMMITTED'
        result = run_once(off, first, family, source.identity, observation(source),
                          calendar, journal, installation=installation, now=NOW, authorized=True)
        assert result['operation'] == 'REUSE' and result['writes'] == 0
        assert calendar.writes == 1 and calendar.reads >= 3
        changed = replace(source, activity='Träning flyttad', location='Ny hall')
        updated_preview = preview(private, family, changed, 'UPDATE')
        calendar.changed_owner = True
        with pytest.raises(Hold, match='FAMILY_DESTINATION_CHANGED'):
            run_once(off, updated_preview, family, source.identity,
                observation(changed), calendar, journal, installation=installation, now=NOW, authorized=True)
        assert calendar.writes == 1
        calendar.changed_owner = False
        result = run_once(off, updated_preview, family, source.identity,
            observation(changed), calendar, journal, installation=installation, now=NOW, authorized=True)
        assert result['operation'] == 'UPDATE' and calendar.writes == 2
        result = run_once(off, updated_preview, family, source.identity,
            observation(changed), calendar, journal, installation=installation, now=NOW, authorized=True)
        assert result['operation'] == 'REUSE' and calendar.writes == 2
        with pytest.raises(Hold, match='CALENDAR_PREVIEW_SOURCE_CHANGED'):
            run_once(off, first, family, source.identity, observation(changed),
                     calendar, journal, installation=installation, now=NOW, authorized=True)


def test_uncertain_readback_blocks_retry_and_alias_create(tmp_path):
    private, family, off, source, journal, calendar, installation = fixture(tmp_path)
    off = {**off, 'enabled': True}
    first = preview(private, family, source, 'CREATE')
    calendar.bad_readback = True
    with patch.object(socket, 'socket', side_effect=AssertionError('NETWORK_BLOCKED')):
        with pytest.raises(Hold, match='FAMILY_UNCERTAIN_NO_RETRY'):
            run_once(off, first, family, source.identity, observation(source),
                     calendar, journal, installation=installation, now=NOW, authorized=True)
        assert calendar.writes == 1
        assert any(row['phase'] == 'PENDING' for row in journal.records(source.identity))
        calendar.bad_readback = False
        with pytest.raises(Hold, match='CALENDAR_PLAN_COPY_JOURNAL_UNVERIFIED'):
            run_once(off, first, family, source.identity, observation(source),
                     calendar, journal, installation=installation, now=NOW, authorized=True)
        assert calendar.writes == 1
        different = replace(source, event_id='another-source-event')
        second = preview(private, family, different, 'CREATE')
        with pytest.raises(Hold, match='FAMILY_CREATE_ALREADY_ATTEMPTED'):
            run_once(off, second, family, different.identity, observation(different),
                     Calendar(family.family_calendar_id), journal, installation=installation, now=NOW, authorized=True)


def test_official_no_and_cancel_hold_without_family_decision_conversion(tmp_path):
    private, family, off, source, journal, calendar, installation = fixture(tmp_path)
    off = {**off, 'enabled': True}
    first = preview(private, family, source, 'CREATE')
    rsvp_root = private / 'rsvp'
    rsvp_root.mkdir(mode=0o700)
    rsvp = RsvpJournal(rsvp_root)
    inv = Invitation(source.child_id, source.child_id, 'team', source.activity,
        source.start, source.location, source.end,
        'https://team.example.invalid/anmalan/synthetic',
        'synthetic-personal-id', 'RSVP-' + 'A' * 32)
    rsvp.put(inv, {'phase': 'COMMITTED', 'submission_diagnostic': 'VERIFIED_COMMITTED',
        'decision': 'NO', 'child_id': source.child_id,
        'activity': source.activity, 'starts_at': source.start.isoformat()})
    with patch.object(socket, 'socket', side_effect=AssertionError('NETWORK_BLOCKED')):
        with pytest.raises(Hold, match='CALENDAR_PLAN_NO_WITHOUT_COPY'):
            run_once(off, first, family, source.identity, observation(source, (inv,)),
                     calendar, journal, installation=installation, now=NOW, authorized=True, rsvp_journal=rsvp)
        assert calendar.writes == 0
        rsvp.put(inv, {'phase': 'COMMITTED', 'submission_diagnostic': 'VERIFIED_COMMITTED',
            'decision': 'YES', 'child_id': source.child_id,
            'activity': source.activity, 'starts_at': source.start.isoformat()})
        result = run_once(off, first, family, source.identity, observation(source, (inv,)),
                          calendar, journal, installation=installation, now=NOW, authorized=True, rsvp_journal=rsvp)
        assert result['operation'] == 'CREATE'
        rsvp.put(inv, {'phase': 'COMMITTED', 'submission_diagnostic': 'VERIFIED_COMMITTED',
            'decision': 'NO', 'child_id': source.child_id,
            'activity': source.activity, 'starts_at': source.start.isoformat()})
        with pytest.raises(Hold, match='CALENDAR_CANCEL_REQUIRES_SEPARATE_PARITY'):
            run_once(off, first, family, source.identity, observation(source, (inv,)),
                     calendar, journal, installation=installation, now=NOW, authorized=True, rsvp_journal=rsvp)
        assert calendar.writes == 1
