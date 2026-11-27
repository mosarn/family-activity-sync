#!/usr/bin/env python3
"""Isolated Calendar-only scaffold and one-use read-only Family acceptance."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import json
import os
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from family_calendar import _projection, plan
from family_overview import render_overview
from family_rsvp import Hold
from live_runtime import load_private_services
from v01_integration import GoogleFamilyTransport, collect_sources, load_family_bundle


ROOT = Path(__file__).resolve().parents[1]
CALENDAR_SCOPE = 'https://www.googleapis.com/auth/calendar.events.readonly'


def _write_new(path: Path, value: dict) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as output:
        json.dump(value, output, ensure_ascii=False, indent=2)
        output.write('\n')


def _write_new_text(path: Path, value: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as output:
        output.write(value)


def scaffold(profile: Path) -> None:
    profile = profile.expanduser().absolute()
    if profile.is_relative_to(ROOT):
        raise Hold('PROFILE_OUTSIDE_SOURCE_REQUIRED')
    profile.mkdir(mode=0o700, parents=True, exist_ok=False)
    config = profile / 'config'
    (profile / 'journal').mkdir(mode=0o700)
    config.mkdir(mode=0o700)
    examples = ROOT / 'config' / 'examples'
    installation = json.loads((examples / 'installation.example.json').read_text())
    google = json.loads((examples / 'google-readonly.example.json').read_text())
    family = json.loads((examples / 'family.example.json').read_text())
    installation.update(mode='read_only', provider_inspection=False,
        digest={'sender': 'reader@example.invalid'},
        writes={'gmail_send': False, 'provider_save': False, 'calendar_write': False},
        components={'google': 'google-readonly.json', 'family': 'family.json'},
        credentials={'google_reader_token': 'calendar-reader-token.json'},
        children=[{'id': 'child-a', 'name': 'Synthetic Child A'},
                  {'id': 'child-b', 'name': 'Synthetic Child B'}])
    source_ids = ('source-a@example.invalid', 'source-b@example.invalid')
    google.update(account='reader@example.invalid', gmail_sources=[],
        calendars=[{'id': source_id, 'kind': 'google'} for source_id in source_ids])
    family.update(family_calendar_id='family-target@example.invalid',
        invitees=['parent@example.invalid'], calendar_only_sources=[],
        sources=[{'calendar_id': source_id, 'child_id': child_id,
                  'provider': 'iCal', 'training_prefixes': ['Training'],
                  'match_prefixes': ['Match']}
                 for source_id, child_id in zip(source_ids, ('child-a', 'child-b'))])
    for name, value in (('installation.json', installation),
                        ('google-readonly.json', google), ('family.json', family)):
        _write_new(config / name, value)
    print('READONLY_003_SCAFFOLD_PASS children=2 sources=2 target=1 writes=0')


def validate(profile: Path, *, live: bool = False):
    profile = profile.expanduser().absolute()
    if (profile.is_symlink() or not profile.is_dir()
            or profile.stat().st_mode & 0o077):
        raise Hold('PROFILE_PRIVATE_REQUIRED')
    config = profile / 'config'
    journal = profile / 'journal'
    if any(path.is_symlink() or not path.is_dir() or path.stat().st_mode & 0o077
           for path in (config, journal)):
        raise Hold('PROFILE_PRIVATE_REQUIRED')
    installation, google, sv, sp, family = load_family_bundle(config)
    if (installation.mode != 'read_only' or installation.provider_inspection
            or any(installation.writes.values()) or sv is not None or sp is not None
            or google.sources or family.calendar_only_sources
            or len(google.calendars) != len(family.sources)
            or {calendar_id for calendar_id, _ in google.calendars} !=
               {source.calendar_id for source in family.sources}
            or any(kind != 'google' for _, kind in google.calendars)
            or family.family_calendar_id in {row[0] for row in google.calendars}):
        raise Hold('PROFILE_BINDING_HOLD')
    if live:
        if any('example.invalid' in (config / name).read_text()
               for name in ('installation.json', 'google-readonly.json', 'family.json')):
            raise Hold('TEST_VALUES_REMAIN_HOLD')
        token = config / installation.credentials['google_reader_token']
        if (token.is_symlink() or not token.is_file()
                or token.stat().st_mode & 0o077):
            raise Hold('CALENDAR_TOKEN_REQUIRED')
        try:
            from google.oauth2.credentials import Credentials
            credentials = Credentials.from_authorized_user_file(str(token), [CALENDAR_SCOPE])
            scopes = credentials.granted_scopes or credentials.scopes
            if set(scopes or ()) != {CALENDAR_SCOPE}:
                raise Hold('CALENDAR_SCOPE_HOLD')
        except Hold:
            raise
        except Exception:
            raise Hold('CALENDAR_TOKEN_INVALID') from None
    return installation, google, family


def _review(profile: Path, installation, google, family, *, services=None, now=None,
            reads_out=None):
    config = profile / 'config'
    services = services or load_private_services(config, installation, None, None)
    if (services.gmail_reader is not None or services.gmail_sender is not None
            or services.calendar_writer is not None or services.provider_for is not None):
        raise Hold('READ_ONLY_CLIENTS_HOLD')
    now = now or datetime.now(ZoneInfo(installation.timezone))
    reads = reads_out if reads_out is not None else {}
    unclassified = []
    unclassified_details = []
    try:
        invitations, sources = collect_sources(None, services.calendar_reader,
            google, family, None, None, now=now,
            authenticated_message=lambda *args: False,
            provider_inspection=False, unclassified_out=unclassified,
            unclassified_details_out=unclassified_details,
            source_reads_out=reads)
        if invitations or any(state != 'complete' for state in reads.values()):
            raise Hold('SOURCE_COMPLETENESS_HOLD')
        destination = GoogleFamilyTransport(family, services.calendar_reader,
            None, installation=installation).list_events()
        reads['family_target'] = 'complete'
        actions = plan(family, sources, destination, source_complete=True,
                       destination_complete=True)
    except Exception:
        reads.setdefault('family_target', 'not_started')
        raise
    counts = Counter(action.operation for action in actions)
    counts['HOLD'] += len(unclassified)
    summary = {'status': 'PASS', 'source_reads': reads,
               'source_activities': len(sources), 'destination_copies': len(destination),
               'unclassified_holds': len(unclassified),
               'actions': {name: counts[name] for name in
                           ('CREATE', 'UPDATE', 'REUSE', 'CANCEL', 'HOLD')},
               'external_writes': 0}
    details = {'activities': [
        {'source_identity': source.identity, 'action': action.operation,
         'reason': action.reason,
         'child_ids': list(getattr(source, 'child_ids', None) or (source.child_id,)),
         'source_calendar_id': getattr(source, 'calendar_id', None) or source.source_id,
         'source_type': 'iCal' if hasattr(source, 'source_id') else 'Google Calendar',
         'original_title': getattr(source, 'activity', None) or source.original_title,
         'original_description': source.original_description,
         'start': source.start.isoformat(), 'end': source.end.isoformat(),
         'location': source.location, 'projection': _projection(family, source)}
        for source, action in zip(sources, actions)],
        'unclassified': [
            {'source_identity': entry['source'].calendar_id + ':' + entry['source'].event_id,
             'source_calendar_id': entry['source'].calendar_id,
             'child_id': entry['source'].child_id,
             'reason': entry['source'].reason,
             'original_title': entry['event']['summary'],
             'start': entry['event']['start'], 'end': entry['event']['end'],
             'location': entry['event'].get('location', '')}
            for entry in unclassified_details]}
    return summary, details


def run(profile: Path) -> None:
    installation, google, family = validate(profile, live=True)
    journal = profile / 'journal'
    try:
        _write_new(journal / 'attempt.json', {'phase': 'RESERVED', 'external_writes': 0})
    except FileExistsError:
        raise Hold('ONE_USE_JOURNAL_RESERVED') from None
    reads = {}
    details = {'activities': [], 'unclassified': []}
    try:
        summary, details = _review(profile, installation, google, family,
                                   reads_out=reads)
        _write_new(journal / 'private-review.json', details)
    except Exception as error:
        code = str(error)
        if not re.fullmatch(r'[A-Z][A-Z0-9_]{1,80}', code):
            code = 'READER_OR_SOURCE_HOLD'
        summary = {'status': 'HOLD', 'reason': code,
                   'source_reads': reads, 'external_writes': 0}
    _write_new_text(journal / 'overview.html',
                    render_overview(summary, details,
                                    installation.communication_language,
                                    google.calendars, installation.children))
    _write_new(journal / 'result.json', summary)
    print('READONLY_003_' + summary['status'] + ' external_writes=0')


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('scaffold', 'validate', 'preflight', 'run'))
    parser.add_argument('--profile', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == 'scaffold':
            scaffold(args.profile)
        elif args.action == 'validate':
            installation, google, family = validate(args.profile)
            print(f'READONLY_003_CONFIG_PASS children={len(installation.children)} '
                  f'sources={len(google.calendars)} target=1 writes=0')
        elif args.action == 'preflight':
            validate(args.profile, live=True)
            if (args.profile / 'journal' / 'attempt.json').exists():
                raise Hold('ONE_USE_JOURNAL_RESERVED')
            print('READONLY_003_PREFLIGHT_PASS')
        else:
            run(args.profile)
    except Hold as error:
        print('READONLY_003_HOLD ' + str(error))
        raise SystemExit(2) from None


if __name__ == '__main__':
    main()
