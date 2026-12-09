"""Opt-in single Family Calendar action from an exact, complete preview.

Reuses family_calendar's planner, durable journal and injected Calendar transport.
No OAuth, scheduler or HTTP client is constructed here.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from family_calendar import (Activity, CalendarOnlyActivity, FamilyJournal,
                             _matches, _projection, _projection_matches,
                             execute_one, plan)
from family_decisions import _private_dir, _private_json
from family_rsvp import Hold, Journal as RsvpJournal
from live_runtime import _verified_no
from v01_integration import Installation


def load_config(path: Path) -> dict:
    """The extra public policy stays disabled until private explicit opt-in."""
    try:
        path = Path(path).expanduser().absolute()
        _private_dir(path.parent)
        value = _private_json(path)
        if (set(value) != {'schema', 'enabled', 'family_calendar_id',
                           'max_preview_age_hours'} or value['schema'] != 1
                or type(value['enabled']) is not bool
                or type(value['family_calendar_id']) is not str
                or not value['family_calendar_id']
                or type(value['max_preview_age_hours']) is not int
                or not 1 <= value['max_preview_age_hours'] <= 48):
            raise ValueError
        return value
    except Exception:
        raise Hold('CALENDAR_WRITER_CONFIG_INVALID') from None


def _preview_row(preview: Path, source_identity: str, now: datetime,
                 maximum_hours: int) -> dict:
    try:
        root = _private_dir(preview)
        result_path = root / 'result.json'
        result = _private_json(result_path)
        age = now.timestamp() - result_path.stat().st_mtime
        if (result.get('status') != 'PASS' or result.get('external_writes') != 0
                or type(result.get('source_reads')) is not dict
                or not result['source_reads']
                or any(state != 'complete' for state in result['source_reads'].values())
                or not 0 <= age <= maximum_hours * 3600):
            raise ValueError
        details = _private_json(root / 'private-review.json')
        rows = details.get('activities')
        if type(rows) is not list:
            raise ValueError
        matches = [row for row in rows if type(row) is dict
                   and row.get('source_identity') == source_identity]
        if len(matches) != 1 or matches[0].get('action') not in {
                'CREATE', 'UPDATE', 'REUSE'} or type(matches[0].get('projection')) is not dict:
            raise ValueError
        return matches[0]
    except Exception:
        raise Hold('CALENDAR_PREVIEW_UNVERIFIED') from None


def run_once(policy: dict, preview: Path, family, source_identity: str,
             observe, transport, journal: FamilyJournal, *, now: datetime,
             installation: Installation, authorized: bool = False,
             rsvp_journal: RsvpJournal | None = None,
             production_owned: dict | None = None) -> dict:
    """One exact CREATE/UPDATE or read-only REUSE; CANCEL is held for later parity.

    observe() supplies one fresh complete source and official-invitation inventory.
    The Calendar transport supplies a fresh complete destination inventory and an
    independent reader for exact GET/readback. It must not be a second scheduler.
    """
    target = getattr(transport, 'calendar_id', None) or getattr(
        getattr(transport, 'config', None), 'family_calendar_id', None)
    if (authorized is not True or policy.get('enabled') is not True
            or not isinstance(installation, Installation)
            or not installation.enabled('calendar_write')
            or type(source_identity) is not str or not source_identity
            or now.tzinfo is None or policy.get('family_calendar_id') != family.family_calendar_id
            or target != family.family_calendar_id
            or not isinstance(journal, FamilyJournal)):
        raise Hold('CALENDAR_WRITER_DISABLED_OR_CONFIG_MISMATCH')
    row = _preview_row(preview, source_identity, now, policy['max_preview_age_hours'])
    observed = observe()
    if (type(observed) is not dict or set(observed) != {
            'sources', 'source_complete', 'official_invitations', 'official_complete',
            'observed_at'}
            or observed['source_complete'] is not True
            or observed['official_complete'] is not True
            or type(observed['sources']) not in (tuple, list)
            or type(observed['official_invitations']) not in (tuple, list)
            or not isinstance(observed['observed_at'], datetime)
            or observed['observed_at'].tzinfo is None
            or not timedelta(0) <= now - observed['observed_at'] <= timedelta(minutes=5)):
        raise Hold('CALENDAR_SOURCE_OR_OSA_INCOMPLETE')
    sources = tuple(observed['sources'])
    matches = [source for source in sources if isinstance(
        source, (Activity, CalendarOnlyActivity)) and source.identity == source_identity]
    if (len(matches) != 1 or len({source.identity for source in sources}) != len(sources)
            or any(not isinstance(source, (Activity, CalendarOnlyActivity)) for source in sources)):
        raise Hold('CALENDAR_SOURCE_IDENTITY_INVALID')
    source = matches[0]
    if (_projection(family, source) != row['projection']
            or row.get('source_uid') != getattr(source, 'ical_uid', None) and
            row.get('source_uid') != getattr(source, 'uid', None)):
        raise Hold('CALENDAR_PREVIEW_SOURCE_CHANGED')
    invitations = tuple(observed['official_invitations'])
    if invitations and rsvp_journal is None:
        raise Hold('CALENDAR_OSA_JOURNAL_REQUIRED')
    for inv in invitations:
        if (getattr(inv, 'child_id', None) == getattr(source, 'child_id', None)
                and getattr(inv, 'starts_at', None) == source.start):
            if (inv.activity != getattr(source, 'activity', None)
                    or inv.location != getattr(source, 'location', None)):
                raise Hold('CALENDAR_OSA_BINDING_AMBIGUOUS')
            record = rsvp_journal.read(inv)
            if record is not None and (not isinstance(record, dict)
                    or record.get('phase') not in {'REQUEST_SENT', 'COMMITTED'}
                    or record.get('phase') == 'COMMITTED' and (
                        record.get('submission_diagnostic') != 'VERIFIED_COMMITTED'
                        or record.get('decision') not in {'YES', 'NO'})):
                raise Hold('CALENDAR_OSA_UNVERIFIED')
    no_bindings = (_verified_no(sources, invitations, rsvp_journal)
                   if invitations else {})
    try:
        copies = tuple(transport.list_events())
    except Exception:
        raise Hold('CALENDAR_DESTINATION_INCOMPLETE') from None
    actions = plan(family, sources, copies, source_complete=True,
                   destination_complete=True, no_bindings=no_bindings,
                   rsvp_journal=rsvp_journal, family_journal=journal,
                   production_owned=production_owned)
    action = actions[sources.index(source)]
    if action.operation == 'CANCEL':
        raise Hold('CALENDAR_CANCEL_REQUIRES_SEPARATE_PARITY')
    if action.operation == 'HOLD':
        raise Hold('CALENDAR_PLAN_' + action.reason)
    if action.operation not in {'CREATE', 'UPDATE', 'REUSE'}:
        raise Hold('CALENDAR_ACTION_INVALID')
    if action.operation in {'CREATE', 'UPDATE'} and action.operation != row['action']:
        raise Hold('CALENDAR_PREVIEW_ACTION_CHANGED')
    if action.operation == 'REUSE':
        receipt = journal.committed_create(source_identity)
        if (receipt is None or receipt.get('event_id') != action.event_id
                or receipt.get('readback') != 'VERIFIED_COMMITTED'):
            raise Hold('CALENDAR_OWNERSHIP_UNVERIFIED')
        try:
            exact = transport.get_exact(action.event_id)
        except Exception:
            raise Hold('CALENDAR_READBACK_UNVERIFIED') from None
        if (not isinstance(exact, dict) or exact.get('id') != action.event_id
                or exact.get('calendar_id') != family.family_calendar_id
                or not _matches(source, exact)
                or not _projection_matches(exact, _projection(family, source))):
            raise Hold('CALENDAR_READBACK_UNVERIFIED')
        return {'operation': 'REUSE', 'event_id': action.event_id,
                'readback': 'VERIFIED_COMMITTED', 'writes': 0}
    event_id = execute_one(family, source, action, transport, journal,
                           source_complete=True, destination_complete=True,
                           no_bindings=no_bindings, rsvp_journal=rsvp_journal,
                           production_owned=production_owned)
    return {'operation': action.operation, 'event_id': event_id,
            'readback': 'VERIFIED_COMMITTED', 'writes': 1}
