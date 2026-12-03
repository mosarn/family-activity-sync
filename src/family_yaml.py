"""Compile a private family.yaml to the existing read-only JSON configuration.

This module does not classify activities or verify provider participation.
"""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from family_rsvp import Hold
from v01_integration import load_family_bundle


class FamilyYamlError(ValueError):
    pass


def _fail(reason: str):
    raise FamilyYamlError(reason)


def _keys(value, required, optional=()):
    if type(value) is not dict or not set(required) <= set(value) or set(value) - set(required) - set(optional):
        _fail('invalid fields')


def _text(value, *, pattern=None):
    if type(value) is not str or not value.strip() or len(value) > 250 or (pattern and not re.fullmatch(pattern, value)):
        _fail('invalid text')
    return value


def _list(value, *, minimum=0, maximum=20):
    if type(value) is not list or not minimum <= len(value) <= maximum:
        _fail('invalid list')
    return value


def _unique(values):
    try:
        if len(set(values)) != len(values):
            _fail('duplicate binding')
    except TypeError:
        _fail('invalid binding')


def _private_file(path: Path) -> Path:
    if (path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077):
        _fail('private file required')
    return path


def _relative_private(root: Path, name: str) -> Path:
    _text(name)
    rel = Path(name)
    if rel.is_absolute() or '..' in rel.parts or rel == Path('.'):
        _fail('invalid private file path')
    path = root / rel
    if any(part.is_symlink() for part in (root / Path(*rel.parts[:i]) for i in range(1, len(rel.parts)))):
        _fail('private file path is a symlink')
    return _private_file(path)


def compile_family(path: Path) -> dict[str, dict]:
    """Return existing JSON documents; no network, output or token access."""
    path = _private_file(Path(path))
    root = path.parent
    try:
        data = yaml.safe_load(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, yaml.YAMLError):
        _fail('invalid YAML')
    _keys(data, ('version', 'timezone', 'mode', 'parents', 'children', 'google', 'sources', 'memberships'),
          ('communication_language', 'check_personal_invitations', 'provider_bindings'))
    if type(data['version']) is not int or data['version'] != 1 or data['mode'] != 'read_only':
        _fail('only read_only version 1 is supported')
    try:
        zone = _text(data['timezone']); ZoneInfo(zone)
    except (ValueError, KeyError):
        _fail('invalid timezone')
    language = data.get('communication_language', 'en')
    if language not in ('en', 'sv'):
        _fail('invalid communication language')
    inspect = data.get('check_personal_invitations', False)
    if type(inspect) is not bool:
        _fail('invalid provider inspection flag')
    parents = _list(data['parents'], minimum=1, maximum=4)
    invitees, recipients = [], []
    for parent in parents:
        _keys(parent, ('id', 'email', 'family_invitee', 'digest_recipient'))
        _text(parent['id'], pattern=r'[A-Za-z0-9_-]{1,60}')
        email = _text(parent['email'], pattern=r'[^@\s]+@[^@\s]+').casefold()
        if type(parent['family_invitee']) is not bool or type(parent['digest_recipient']) is not bool:
            _fail('invalid parent flag')
        if parent['family_invitee']: invitees.append(email)
        if parent['digest_recipient']: recipients.append(email)
    _unique([p['id'] for p in parents]); _unique([p['email'].casefold() for p in parents])
    if not invitees or len(recipients) > 2:
        _fail('invalid recipients')
    children = _list(data['children'], minimum=1)
    for child in children:
        _keys(child, ('id', 'name'))
        _text(child['id'], pattern=r'[A-Za-z0-9_-]{1,60}'); _text(child['name'])
    _unique([c['id'] for c in children]); child_ids = {c['id'] for c in children}
    _keys(data['google'], ('reader_account', 'family_calendar_id'))
    account = _text(data['google']['reader_account'], pattern=r'[^@\s]+@[^@\s]+').casefold()
    family_id = _text(data['google']['family_calendar_id'])
    _keys(data['sources'], ('google_calendars',), ('gmail_invitations', 'direct_ical'))
    calendars = _list(data['sources']['google_calendars'], minimum=1)
    for source in calendars:
        _keys(source, ('id', 'calendar_id', 'kind', 'scope'))
        _text(source['id'], pattern=r'[A-Za-z0-9_-]{1,60}')
        _text(source['calendar_id'])
        if source['kind'] not in ('google', 'ical_subscription') or source['scope'] not in ('club_schedule', 'personal'):
            _fail('invalid calendar source')
    _unique([s['id'] for s in calendars]); _unique([s['calendar_id'] for s in calendars])
    if family_id in {s['calendar_id'] for s in calendars}:
        _fail('Family target cannot be a source')
    calendar_by_id = {s['id']: s for s in calendars}
    mail = _list(data['sources'].get('gmail_invitations', []))
    for source in mail:
        _keys(source, ('id', 'provider', 'sender_address'))
        _text(source['id'], pattern=r'[A-Za-z0-9_-]{1,60}')
        _text(source['sender_address'], pattern=r'[^@\s]+@[^@\s]+')
        if source['provider'] not in ('svenskalag', 'sportadmin'):
            _fail('invalid invitation provider')
    _unique([s['id'] for s in mail]); mail_by_id = {s['id']: s for s in mail}
    direct = _list(data['sources'].get('direct_ical', []))
    direct_json = []
    for source in direct:
        _keys(source, ('id', 'url_file', 'children'), ('category_children',))
        sid = _text(source['id'], pattern=r'[A-Za-z0-9_-]{1,60}')
        bound = _list(source['children'], minimum=1)
        for child in bound: _text(child, pattern=r'[A-Za-z0-9_-]{1,60}')
        if any(c not in child_ids for c in bound): _fail('unknown child')
        _unique(bound)
        mapping = source.get('category_children', {})
        if type(mapping) is not dict:
            _fail('invalid category mapping')
        for category, members in mapping.items():
            _text(category)
            _list(members, minimum=1)
            for child in members: _text(child, pattern=r'[A-Za-z0-9_-]{1,60}')
            if not set(members) <= set(bound): _fail('unknown category child')
            _unique(members)
        url = _relative_private(root, source['url_file']).read_text(encoding='utf-8').strip()
        direct_json.append({'id': sid, 'type': 'calendar_only', 'children': bound,
                            'url': url, **({'category_children': mapping} if mapping else {})})
    _unique([s['id'] for s in direct]); _unique([s['url'] for s in direct_json])
    _unique([s['id'] for s in calendars + mail + direct])
    memberships = _list(data['memberships'], minimum=1)
    rules = []
    for member in memberships:
        _keys(member, ('id', 'child', 'organization', 'team', 'provider', 'calendar_source', 'watch'),
              ('invitation_source', 'provider_team_id', 'group'))
        _text(member['id'], pattern=r'[A-Za-z0-9_-]{1,60}')
        _text(member['child'], pattern=r'[A-Za-z0-9_-]{1,60}')
        if member['child'] not in child_ids: _fail('unknown child')
        _text(member['organization']); _text(member['team'])
        if 'group' in member: _text(member['group'])
        if member['provider'] not in ('svenskalag', 'sportadmin', 'ical'):
            _fail('invalid provider')
        _text(member['calendar_source'], pattern=r'[A-Za-z0-9_-]{1,60}')
        if member['calendar_source'] not in calendar_by_id:
            _fail('unknown calendar source')
        if member['provider'] != 'ical':
            if 'invitation_source' in member:
                _text(member['invitation_source'], pattern=r'[A-Za-z0-9_-]{1,60}')
            invitation = mail_by_id.get(member.get('invitation_source'))
            if inspect and (not invitation or invitation['provider'] != member['provider']):
                _fail('provider invitation source missing')
        elif 'invitation_source' in member:
            _fail('iCal cannot use provider invitation')
        _keys(member['watch'], ('training_prefixes', 'match_prefixes'))
        prefixes = {}
        for key in ('training_prefixes', 'match_prefixes'):
            prefixes[key] = _list(member['watch'][key], maximum=10)
            for prefix in prefixes[key]: _text(prefix)
        if not prefixes['training_prefixes'] and not prefixes['match_prefixes']:
            _fail('watch prefixes required')
        rule = {'calendar_id': calendar_by_id[member['calendar_source']]['calendar_id'],
                'child_id': member['child'], 'provider': {'svenskalag': 'Svenskalag',
                'sportadmin': 'SportAdmin', 'ical': 'iCal'}[member['provider']],
                'team': _text(member['team']), **prefixes}
        if 'group' in member:
            rule['group'] = _text(member['group'])
        if 'provider_team_id' in member:
            if not inspect or member['provider'] == 'ical': _fail('unverified provider team')
            rule['team_id'] = _text(member['provider_team_id'])
        elif inspect and member['provider'] != 'ical':
            _fail('verified provider team required')
        rules.append(rule)
    _unique([m['id'] for m in memberships]); _unique([(r['calendar_id'], r['child_id']) for r in rules])
    if any(s['scope'] == 'personal' for s in calendars):
        _fail('personal calendar scope requires separately verified binding')
    google = {'schema': 1, 'account': account, 'gmail_days': 60, 'gmail_max_messages': 250,
              'sent_max_messages': 10, 'calendar_max_events': 250, 'calendar_days': 7,
              'gmail_sources': [{'provider': {'svenskalag': 'Svenskalag', 'sportadmin': 'SportAdmin'}[s['provider']],
                                 'address': s['sender_address'].casefold()} for s in mail] if inspect else [],
              'calendars': [{'id': s['calendar_id'], 'kind': s['kind']} for s in calendars]}
    family = {'schema': 1, 'family_calendar_id': family_id, 'timezone': zone,
              'invitees': invitees, 'sources': rules, 'calendar_only_sources': direct_json}
    components = {'google': 'google-readonly.json', 'family': 'family.json'}
    credentials = {'google_reader_token': 'google-reader-token.json'}
    extra = {}
    if inspect:
        _keys(data.get('provider_bindings'), ('svenskalag', 'sportadmin', 'form_base'))
        for provider in ('svenskalag', 'sportadmin'):
            try:
                raw = json.loads(_relative_private(root, data['provider_bindings'][provider]).read_text())
                if type(raw) is not dict or type(raw.get(provider + '_teams')) is not list:
                    _fail('invalid provider bindings')
            except (OSError, UnicodeError, json.JSONDecodeError):
                _fail('invalid provider bindings')
            extra[provider + '.json'] = raw
        # Exact team binding is checked again by load_family_bundle after output.
        teams = {'svenskalag': extra['svenskalag.json']['svenskalag_teams'],
                 'sportadmin': extra['sportadmin.json']['sportadmin_teams']}
        for provider, rows in teams.items():
            if any(type(r) is not dict or not {'team_id', 'child_id', 'child_name', 'sender'} <= set(r)
                   for r in rows):
                _fail('invalid provider bindings')
            expected = {(r['team_id'], r['child_id']) for r in rules
                        if r['provider'].casefold() == provider}
            actual = {(r['team_id'], r['child_id']) for r in rows}
            intended_senders = {
                (m['provider_team_id'], m['child']):
                mail_by_id[m['invitation_source']]['sender_address'].casefold()
                for m in memberships if m['provider'] == provider
            }
            if (expected != actual or len(actual) != len(rows)
                    or any(r['child_name'] != dict((c['id'], c['name']) for c in children).get(r['child_id'])
                           or r['sender'].casefold() != intended_senders.get((r['team_id'], r['child_id']))
                           for r in rows)):
                _fail('provider binding conflict')
        components.update({'svenskalag': 'svenskalag.json', 'sportadmin': 'sportadmin.json',
                           'owner': 'private-access.json'})
        credentials.update({'gmail_sender_token': 'gmail-sender-token.json',
                            'calendar_writer_token': 'calendar-writer-token.json',
                            'svenskalag_session': 'svenskalag-session.json',
                            'sportadmin_session': 'sportadmin-session.json'})
        form_base = _text(data['provider_bindings']['form_base'])
        digest = {'sender': account, 'recipient': recipients[0] if recipients else invitees[0],
                  'recipients': recipients, 'form_base': form_base, 'delivery': 'family'}
    else:
        if 'provider_bindings' in data: _fail('provider bindings require inspection')
        digest = {'sender': account, 'recipients': recipients, 'delivery': 'family'}
    installation = {'schema': 1, 'mode': 'read_only', 'provider_inspection': inspect,
                    'communication_language': language, 'timezone': zone,
                    'digest': digest, 'schedules': {'collect': '06:00', 'family': '06:20', 'digest': '07:00'},
                    'writes': {'gmail_send': False, 'provider_save': False, 'calendar_write': False},
                    'components': components, 'children': children, 'credentials': credentials}
    return {'installation.json': installation, 'google-readonly.json': google,
            'family.json': family, **extra}


def render_family(path: Path, output: Path) -> tuple[str, ...]:
    """Write once to a new private directory, then validate with existing loaders."""
    documents = compile_family(path)
    output = Path(output)
    if output.exists(): _fail('output already exists')
    output.mkdir(mode=0o700)
    try:
        for name, value in documents.items():
            target = output / name
            with target.open('x', encoding='utf-8') as stream:
                os.chmod(target, 0o600)
                json.dump(value, stream, ensure_ascii=False, indent=2)
                stream.write('\n')
        load_family_bundle(output)
    except (OSError, Hold, ValueError) as exc:
        for child in output.iterdir(): child.unlink()
        output.rmdir()
        raise FamilyYamlError('generated JSON rejected by existing schema') from exc
    return tuple(documents)


def main() -> int:
    parser = argparse.ArgumentParser(description='Validate and render private read-only family.yaml')
    parser.add_argument('family_yaml', type=Path)
    parser.add_argument('--output', type=Path, help='new private output directory; omitted for validation only')
    args = parser.parse_args()
    try:
        names = render_family(args.family_yaml, args.output) if args.output else tuple(compile_family(args.family_yaml))
    except (FamilyYamlError, OSError, ValueError) as exc:
        parser.exit(2, 'FAMILY_YAML_HOLD: ' + str(exc) + '\n')
    print('FAMILY_YAML_PASS files=' + str(len(names)) + ' writes=0')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
