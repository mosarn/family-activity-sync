"""Private, one-use Family read-only preview over the existing live Family job."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import json
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from family_calendar import _projection
from family_overview import render_overview
from family_rsvp import Hold
from family_yaml import FamilyYamlError, compile_family, render_family
from google_readonly import _stored_scopes
from live_runtime import load_private_services, run_live_tick
from v01_integration import load_family_bundle

PROJECT = Path(__file__).resolve().parents[1]
ACTIONS = ('CREATE', 'UPDATE', 'REUSE', 'CANCEL', 'HOLD')


def _private_dir(path: Path) -> Path:
    path = Path(path).expanduser().absolute()
    if (path.is_symlink() or not path.is_dir() or
            stat.S_IMODE(path.stat().st_mode) & 0o077):
        raise Hold('PRIVATE_DIRECTORY_REQUIRED')
    return path


def _private_file(path: Path) -> Path:
    path = Path(path)
    if (path.is_symlink() or not path.is_file() or
            stat.S_IMODE(path.stat().st_mode) & 0o077):
        raise Hold('PRIVATE_FILE_REQUIRED')
    return path


def _new_file(path: Path, content: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def _json(path: Path, value: dict) -> None:
    _new_file(path, json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def _copy_private(src: Path, dest: Path) -> None:
    _private_file(src)
    # O_EXCL prevents replacing anything in the newly reserved preview.
    _new_file(dest, src.read_text(encoding='utf-8'))


def validate(path: Path) -> dict:
    path = _private_file(Path(path).expanduser().absolute())
    documents = compile_family(path)
    with TemporaryDirectory(prefix='fas-family-validate-') as name:
        root = Path(name)
        # Validate the compiled output through the existing JSON loader.
        generated = root / 'generated'
        generated.mkdir(mode=0o700)
        for filename, value in documents.items():
            _json(generated / filename, value)
        load_family_bundle(generated)
    return documents


def _details(family, captured: dict) -> dict:
    activities = []
    for source, action in zip(captured.get('sources', ()), captured.get('actions', ())):
        activities.append({
            'source_identity': source.identity, 'action': action.operation,
            'reason': action.reason,
            'child_ids': list(getattr(source, 'child_ids', None) or (source.child_id,)),
            'source_calendar_id': getattr(source, 'calendar_id', None) or source.source_id,
            'source_type': 'iCal' if hasattr(source, 'source_id') else 'Google Calendar',
            'original_title': getattr(source, 'activity', None) or source.original_title,
            'original_description': source.original_description,
            'start': source.start.isoformat(), 'end': source.end.isoformat(),
            'location': source.location, 'projection': _projection(family, source),
        })
    candidates = [{
        'source_calendar_id': source.calendar_id, 'child_id': source.child_id,
        'reason': source.reason, 'original_title': source.original_title,
        'start': source.start.isoformat() if source.start else None,
        'end': source.end.isoformat() if source.end else None,
        'source_label': source.source_label,
    } for source in captured.get('unclassified', ())]
    return {'activities': activities, 'uncertain_candidates': candidates}


def preview(yaml_path: Path, output: Path, *, secrets_dir: Path | None = None,
            services=None, now: datetime | None = None) -> dict:
    yaml_path = _private_file(Path(yaml_path).expanduser().absolute())
    documents = validate(yaml_path)
    installation = documents['installation.json']
    if (installation['mode'] != 'read_only' or any(installation['writes'].values())
            or installation['schedules'].get('family') is None):
        raise Hold('PREVIEW_READ_ONLY_REQUIRED')
    secrets_dir = _private_dir(secrets_dir or yaml_path.parent)
    token_name = installation['credentials']['google_reader_token']
    token = _private_file(secrets_dir / token_name)
    _stored_scopes(token, calendar_only=not installation['provider_inspection'])
    output = Path(output).expanduser().absolute()
    if output.resolve().is_relative_to(PROJECT) or output.is_symlink():
        raise Hold('PREVIEW_PRIVATE_OUTPUT_REQUIRED')
    _private_dir(output.parent)
    if output.exists():
        raise Hold('PREVIEW_ALREADY_EXISTS')
    output.mkdir(mode=0o700)
    config = output / 'config'
    render_family(yaml_path, config)
    _copy_private(token, config / token_name)
    for name in ('svenskalag_session', 'sportadmin_session'):
        filename = installation['credentials'].get(name)
        if filename and (secrets_dir / filename).exists():
            _copy_private(secrets_dir / filename, config / filename)
    for name in ('family-approved-text.json', 'production-owned-readonly.json'):
        if (secrets_dir / name).exists():
            _copy_private(secrets_dir / name, config / name)
    loaded, google, sv, sp, family = load_family_bundle(config)
    journal = output / 'journal'
    journal.mkdir(mode=0o700)
    _json(output / 'attempt.json', {'phase': 'RESERVED', 'external_writes': 0})
    captured = {}
    now = now or datetime.now(ZoneInfo(loaded.timezone))
    summary = {'status': 'HOLD', 'reason': 'FAMILY_PREVIEW_HOLD',
               'source_reads': {}, 'selected_for_plan': 0,
               'verified_personal_invitations': 0, 'uncertain_candidates': 0,
               'actions': {action: 0 for action in ACTIONS},
               'calendar_actions_executed': 0, 'external_writes': 0}
    details = {'activities': [], 'uncertain_candidates': []}
    try:
        clients = services or load_private_services(config, loaded, sv, sp)
        if (clients.gmail_sender is not None or clients.calendar_writer is not None
                or (not loaded.provider_inspection and (clients.gmail_reader is not None
                     or clients.provider_for is not None))):
            raise Hold('PREVIEW_WRITER_OR_PROVIDER_UNEXPECTED')
        tick = run_live_tick(config, journal, now, clients, family_preview_out=captured)
        if set(tick) != {'family'} or tick['family']['writes'] != 0:
            raise Hold('PREVIEW_JOB_UNVERIFIED')
        details = _details(family, captured)
        counts = Counter(action.operation for action in captured.get('actions', ()))
        summary.update(status='PASS', reason=None,
            source_reads=dict(captured['source_reads']),
            selected_for_plan=len(captured['sources']),
            verified_personal_invitations=captured['invitation_count'],
            uncertain_candidates=len(captured['unclassified']),
            actions={action: counts[action] for action in ACTIONS})
    except Exception as error:
        reason = captured.get('reason') or str(error)
        if not re.fullmatch(r'[A-Z][A-Z0-9_]{1,80}', reason):
            reason = 'FAMILY_PREVIEW_HOLD'
        summary.update(reason=reason,
            source_reads=dict(captured.get('source_reads', {})),
            uncertain_candidates=len(captured.get('unclassified', ())))
        if captured.get('unclassified'):
            details = _details(family, captured)
    # Detailed names/IDs live only in this private 0600 report. The HTML shows
    # selected activities and an aggregate candidate count, never the club feed.
    _json(output / 'private-review.json', details)
    html_details = {'activities': details['activities'], 'unclassified': []}
    _new_file(output / 'overview.html', render_overview(summary, html_details,
        loaded.communication_language, google.calendars, loaded.children))
    _json(output / 'result.json', summary)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(prog='family')
    commands = parser.add_subparsers(dest='command', required=True)
    for command in ('validate', 'preview'):
        part = commands.add_parser(command)
        part.add_argument('--config', required=True, type=Path, help='private family.yaml')
        if command == 'preview':
            part.add_argument('--output', required=True, type=Path,
                              help='new private one-use output directory')
            part.add_argument('--secrets', type=Path,
                              help='private directory with google-reader-token.json')
    args = parser.parse_args()
    try:
        if args.command == 'validate':
            documents = validate(args.config)
            print('FAMILY_VALIDATE_PASS children=' +
                str(len(documents['installation.json']['children'])) + ' writes=0')
        else:
            result = preview(args.config, args.output, secrets_dir=args.secrets)
            reads = result['source_reads']
            complete = sum(value == 'complete' for value in reads.values())
            unresolved = sum(value in {'incomplete', 'failed', 'not_started'}
                             for value in reads.values())
            print('FAMILY_PREVIEW_' + result['status'] + ' reason=' +
                str(result['reason'] or 'NONE') + ' sources_complete=' +
                str(complete) + ' sources_unresolved=' + str(unresolved) +
                ' selected=' + str(result['selected_for_plan']) +
                ' candidates=' + str(result['uncertain_candidates']) +
                ' action_holds=' + str(result['actions']['HOLD']) +
                ' external_writes=0')
            return 0 if result['status'] == 'PASS' else 2
    except (FamilyYamlError, Hold, OSError, ValueError, KeyError) as error:
        code = (str(error).upper().replace(' ', '_').replace('-', '_')
                if isinstance(error, FamilyYamlError) else str(error))
        if not re.fullmatch(r'[A-Z][A-Z0-9_]{1,80}', code):
            code = 'FAMILY_CONFIG_HOLD'
        print('FAMILY_' + args.command.upper() + '_HOLD reason=' + code)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
