"""Networkless coverage-only recognition of legacy production Family copies."""
from dataclasses import replace
from datetime import datetime, timedelta
import json
from pathlib import Path

import pytest

from family_calendar import (Activity, execute_one, load_config,
                             load_production_owned, plan)
from family_calendar_demo import SyntheticCalendar
from family_rsvp import Hold


EXAMPLE = Path(__file__).resolve().parents[1] / 'config/examples/family.example.json'


def fixture(tmp_path):
    config = load_config(EXAMPLE)
    start = datetime.fromisoformat('2030-12-02T17:00:00+01:00')
    source = Activity(config.sources[0].calendar_id, 'event-one', 'uid-one',
        config.sources[0].child_id, 'Training', 'TRAINING', start,
        start + timedelta(hours=1), 'Hall')
    copy = {'id': 'old-copy', 'calendar_id': config.family_calendar_id,
            'status': 'confirmed', 'summary': source.child_id + ' – Training',
            'description': 'ChildrenActivitiesAutomation: managed-copy\n'
                           'Source identity: ' + source.identity + '\n',
            'start': {'dateTime': source.start.isoformat()},
            'end': {'dateTime': source.end.isoformat()}, 'location': source.location}
    binding = {'source_identity': source.identity, 'source_uid': source.ical_uid,
               'child_id': source.child_id, 'activity': source.activity,
               'start': source.start.isoformat(), 'end': source.end.isoformat(),
               'location': source.location, 'copy_id': copy['id'],
               'production_create_sha256': 'a' * 64}
    manifest = tmp_path / 'production-owned-readonly.json'
    manifest.write_text(json.dumps({'schema': 1,
        'family_calendar_id': config.family_calendar_id, 'bindings': [binding]}))
    manifest.chmod(0o600)
    return config, source, copy, manifest


def planned(config, source, copies, bindings):
    return plan(config, (source,), tuple(copies), source_complete=True,
                destination_complete=True, production_owned=bindings)[0]


def test_exact_legacy_copy_is_coverage_only(tmp_path):
    config, source, copy, manifest = fixture(tmp_path)
    bindings = load_production_owned(manifest, config)
    action = planned(config, source, (copy,), bindings)
    assert (action.operation, action.reason, action.event_id) == (
        'HOLD', 'EXISTING_PRODUCTION_OWNED', copy['id'])
    transport = SyntheticCalendar(tmp_path, config.family_calendar_id)
    with pytest.raises(Hold, match='^FAMILY_ACTION_NOT_WRITABLE$'):
        execute_one(config, source, action, transport, None,
                    source_complete=True, destination_complete=True,
                    production_owned=bindings)
    assert transport.writes == 0


def test_other_occurrence_and_changed_identity_do_not_inherit_binding(tmp_path):
    config, source, copy, manifest = fixture(tmp_path)
    bindings = load_production_owned(manifest, config)
    next_occurrence = replace(source, event_id='next-occurrence',
        ical_uid='uid-next', start=source.start + timedelta(days=7),
        end=source.end + timedelta(days=7))
    assert planned(config, next_occurrence, (copy,), bindings).reason != 'EXISTING_PRODUCTION_OWNED'
    recurring_occurrence = replace(next_occurrence, ical_uid=source.ical_uid)
    assert planned(config, recurring_occurrence, (copy,), bindings).reason == 'PRODUCTION_BINDING_CONFLICT'
    changed_identity = replace(source, event_id='changed-id')
    assert planned(config, changed_identity, (copy,), bindings).reason == 'PRODUCTION_BINDING_CONFLICT'
    changed_uid = replace(source, ical_uid='changed-uid')
    assert planned(config, changed_uid, (copy,), bindings).reason == 'PRODUCTION_BINDING_CONFLICT'


def test_missing_or_changed_copy_holds_before_create(tmp_path):
    config, source, copy, manifest = fixture(tmp_path)
    bindings = load_production_owned(manifest, config)
    assert planned(config, source, (), bindings).reason == 'PRODUCTION_COPY_UNVERIFIED'
    wrong = {**copy, 'description': 'unowned'}
    assert planned(config, source, (wrong,), bindings).reason == 'PRODUCTION_COPY_UNVERIFIED'
    changed = replace(source, activity='Changed training')
    assert planned(config, changed, (copy,), bindings).reason == 'PRODUCTION_SOURCE_CHANGED'


def test_manifest_is_private_and_does_not_match_by_title(tmp_path):
    config, source, copy, manifest = fixture(tmp_path)
    bindings = load_production_owned(manifest, config)
    same_title = replace(source, event_id='different', ical_uid='different')
    assert planned(config, same_title, (copy,), bindings).reason != 'EXISTING_PRODUCTION_OWNED'
    manifest.chmod(0o644)
    with pytest.raises(Hold, match='^PRODUCTION_BINDINGS_INVALID$'):
        load_production_owned(manifest, config)
