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
from google_readonly import CALENDAR_ONLY_SCOPES, _allowed_scopes, _stored_scopes
from live_runtime import load_private_services, run_live_tick
from v01_integration import load_family_bundle

PROJECT = Path(__file__).resolve().parents[1]
ACTIONS = ('CREATE', 'UPDATE', 'REUSE', 'CANCEL', 'HOLD')
TEAM_CODE = re.compile(r'[A-Za-z]{1,3}[0-9]{2,4}\Z')
TITLE_TEAM_CODE = re.compile(r'(?<!\w)[A-Za-z]{1,3}[0-9]{2,4}(?!\w)', re.IGNORECASE)
TEXT_GROUP = re.compile(r'[A-Za-zÅÄÖåäö0-9]+(?: [A-Za-zÅÄÖåäö0-9]+)+\Z')


def _has_exact_group(title: str, group: str) -> bool:
    """Require a configured whole phrase bounded by title separators."""
    if not TEXT_GROUP.fullmatch(group):
        return False
    phrase = r' +'.join(re.escape(part) for part in group.split(' '))
    return bool(re.search(r'(?<![\w/\-])' + phrase +
                          r'(?=$| +$| +[-:|,;()\[\]]|[:|,;()\[\]])',
                          title, re.IGNORECASE))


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


def connect_google(client_path: Path, token_path: Path, *, flow_type=None) -> None:
    """Obtain a Calendar-only grant in the user's browser; never overwrite a token."""
    client_path = _private_file(Path(client_path).expanduser().absolute())
    _private_dir(client_path.parent)
    token_path = Path(token_path).expanduser().absolute()
    _private_dir(token_path.parent)
    if (client_path.resolve().is_relative_to(PROJECT)
            or token_path.resolve().is_relative_to(PROJECT)):
        raise Hold('GOOGLE_PRIVATE_PATH_REQUIRED')
    if token_path.is_symlink() or token_path.exists() or token_path.name != 'google-reader-token.json':
        raise Hold('GOOGLE_TOKEN_DESTINATION_UNAVAILABLE')
    try:
        client = json.loads(client_path.read_text(encoding='utf-8'))
        if (type(client) is not dict or set(client) != {'installed'}
                or not isinstance(client['installed'], dict)
                or not all(client['installed'].get(key) for key in
                           ('client_id', 'client_secret', 'auth_uri', 'token_uri'))
                or client['installed']['auth_uri'] != 'https://accounts.google.com/o/oauth2/auth'
                or client['installed']['token_uri'] != 'https://oauth2.googleapis.com/token'):
            raise ValueError
    except (ValueError, UnicodeError):
        raise Hold('GOOGLE_DESKTOP_CLIENT_REQUIRED') from None
    if flow_type is None:
        from google_auth_oauthlib.flow import InstalledAppFlow as flow_type
    try:
        flow = flow_type.from_client_secrets_file(str(client_path), list(CALENDAR_ONLY_SCOPES))
        credentials = flow.run_local_server(port=0, open_browser=True,
                                            timeout_seconds=600)
    except Exception:
        raise Hold('GOOGLE_OAUTH_FAILED') from None
    granted = credentials.granted_scopes
    if isinstance(granted, str):
        granted = granted.split()
    if not credentials.valid or not credentials.refresh_token or not _allowed_scopes(granted,
            calendar_only=True) or frozenset(granted) != frozenset(CALENDAR_ONLY_SCOPES):
        raise Hold('GOOGLE_READER_SCOPE_INVALID')
    payload = credentials.to_json()
    try:
        stored = json.loads(payload)
        if not _allowed_scopes(stored.get('scopes'), calendar_only=True) or \
                frozenset(stored['scopes']) != frozenset(CALENDAR_ONLY_SCOPES):
            raise ValueError
    except ValueError:
        raise Hold('GOOGLE_READER_SCOPE_INVALID') from None
    _new_file(token_path, payload + '\n')


def _team_activity_rows(family, candidates) -> tuple[list[dict], list]:
    """Present exact team-code or configured group matches outside the action plan."""
    team_rows, other = [], []
    for source in candidates:
        title = source.original_title
        if (source.reason not in {'PERSONAL_RELEVANCE_UNVERIFIED',
                                  'TITLE_UNCLASSIFIED', 'CHILD_TO_CONFIRM'}
                or not isinstance(title, str) or source.start is None
                or source.end is None):
            other.append(source)
            continue
        tokens = {match.group().casefold() for match in TITLE_TEAM_CODE.finditer(title)}
        code_matches = [rule for rule in family.sources
                   if rule.calendar_id == source.calendar_id
                   and isinstance(rule.team, str) and TEAM_CODE.fullmatch(rule.team)
                   and tokens == {rule.team.casefold()}
                   and re.search(r'(?<!\w)' + re.escape(rule.team) +
                       r'(?!\w|[-/][A-Za-z0-9])', title, re.IGNORECASE)]
        group_matches = [rule for rule in family.sources
                         if rule.calendar_id == source.calendar_id
                         and isinstance(rule.group, str)
                         and _has_exact_group(title, rule.group)]
        # A second configured label, or a code alongside a group, is ambiguous.
        matches = code_matches if not group_matches else (
            group_matches if not tokens and not code_matches else [])
        if len(group_matches) > 1:
            matches = []
        if len(matches) != 1 or source.child_id not in (None, matches[0].child_id):
            other.append(source)  # Multiple teams or children remain HOLD.
            continue
        team_rows.append({
            'source_calendar_id': source.calendar_id,
            'source_event_id': source.event_id, 'source_uid': source.ical_uid,
            'child_id': matches[0].child_id,
            'team': matches[0].team, 'group': matches[0].group,
            'original_title': title,
            'start': source.start.isoformat(), 'end': source.end.isoformat(),
            'location': source.location,
            'action': 'NOT_CONFIRMED',
            'reason': ('TEAM_ACTIVITY_TYPE_UNSUPPORTED' if
                       source.reason == 'TITLE_UNCLASSIFIED' else
                       'TEAM_ACTIVITY_NOT_CONFIRMED'),
            'activity_type': ('UNSUPPORTED' if source.reason == 'TITLE_UNCLASSIFIED'
                              else 'UNCONFIRMED'),
        })
    return team_rows, other


def _details(family, captured: dict, *, team_view=False) -> dict:
    activities = []
    for source, action in zip(captured.get('sources', ()), captured.get('actions', ())):
        activities.append({
            'source_identity': source.identity, 'action': action.operation,
            'source_event_id': getattr(source, 'event_id', None),
            'source_uid': getattr(source, 'ical_uid', None) or getattr(source, 'uid', None),
            'occurrence_id': getattr(source, 'occurrence_id', None),
            'reason': action.reason,
            'child_ids': list(getattr(source, 'child_ids', None) or (source.child_id,)),
            'source_calendar_id': getattr(source, 'calendar_id', None) or source.source_id,
            'source_type': 'iCal' if hasattr(source, 'source_id') else 'Google Calendar',
            'original_title': getattr(source, 'activity', None) or source.original_title,
            'original_description': source.original_description,
            'start': source.start.isoformat(), 'end': source.end.isoformat(),
            'location': source.location, 'projection': _projection(family, source),
        })
    team_rows, remaining = (_team_activity_rows(family, captured.get('unclassified', ()))
                            if team_view else ([], captured.get('unclassified', ())))
    candidates = [{
        'source_calendar_id': source.calendar_id, 'child_id': source.child_id,
        'reason': source.reason, 'original_title': source.original_title,
        'start': source.start.isoformat() if source.start else None,
        'end': source.end.isoformat() if source.end else None,
        'location': source.location, 'source_label': source.source_label,
    } for source in remaining]
    return {'activities': activities, 'team_activities': team_rows,
            'uncertain_candidates': candidates}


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
               'team_activities': 0, 'other_uncertain_candidates': 0,
               'actions': {action: 0 for action in ACTIONS},
               'calendar_actions_executed': 0, 'external_writes': 0}
    details = {'activities': [], 'team_activities': [], 'uncertain_candidates': []}
    try:
        clients = services or load_private_services(config, loaded, sv, sp)
        if (clients.gmail_sender is not None or clients.calendar_writer is not None
                or (not loaded.provider_inspection and (clients.gmail_reader is not None
                     or clients.provider_for is not None))):
            raise Hold('PREVIEW_WRITER_OR_PROVIDER_UNEXPECTED')
        tick = run_live_tick(config, journal, now, clients, family_preview_out=captured)
        if set(tick) != {'family'} or tick['family']['writes'] != 0:
            raise Hold('PREVIEW_JOB_UNVERIFIED')
        details = _details(family, captured, team_view=True)
        counts = Counter(action.operation for action in captured.get('actions', ()))
        summary.update(status='PASS', reason=None,
            source_reads=dict(captured['source_reads']),
            selected_for_plan=len(captured['sources']),
            verified_personal_invitations=captured['invitation_count'],
            uncertain_candidates=len(captured['unclassified']),
            team_activities=len(details['team_activities']),
            other_uncertain_candidates=len(details['uncertain_candidates']),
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
            summary['other_uncertain_candidates'] = len(details['uncertain_candidates'])
    # Detailed IDs and other uncertain rows stay in the private 0600 report.
    # HTML shows only selected rows, exact team matches and aggregate remainder.
    _json(output / 'private-review.json', details)
    # Private display names for Family Decisions and the local Digest preview.
    # Source IDs are used as labels; no account or calendar data enters Git.
    display_sources = {source['id']: source['id']
                       for source in documents['google-readonly.json']['calendars']}
    display_sources.update({source['id']: source['id']
                            for source in documents['family.json']['calendar_only_sources']})
    display_sources[documents['family.json']['family_calendar_id']] = documents['family.json']['family_calendar_id']
    _json(output / 'display.json', {
        'timezone': installation['timezone'],
        'children': {child['id']: child['name'] for child in installation['children']},
        'calendars': display_sources,
    })
    html_details = {'activities': details['activities'], 'unclassified': []}
    html_details['team_activities'] = details['team_activities']
    _new_file(output / 'overview.html', render_overview(summary, html_details,
        loaded.communication_language, google.calendars, loaded.children))
    _json(output / 'result.json', summary)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(prog='family')
    commands = parser.add_subparsers(dest='command', required=True)
    for command in ('validate', 'preview', 'connect-google'):
        part = commands.add_parser(command)
        if command == 'connect-google':
            part.add_argument('--client', required=True, type=Path,
                              help='private Google Desktop OAuth client JSON')
            part.add_argument('--token', required=True, type=Path,
                              help='new private google-reader-token.json')
            continue
        part.add_argument('--config', required=True, type=Path, help='private family.yaml')
        if command == 'preview':
            part.add_argument('--output', required=True, type=Path,
                              help='new private one-use output directory')
            part.add_argument('--secrets', type=Path,
                              help='private directory with google-reader-token.json')
    args = parser.parse_args()
    try:
        if args.command == 'connect-google':
            connect_google(args.client, args.token)
            print('FAMILY_CONNECT_GOOGLE_PASS scopes=calendar.events.readonly token=private')
        elif args.command == 'validate':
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
