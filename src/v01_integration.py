"""Small v0.1 wiring over the staged RSVP, Digest and Family engines.

All remote clients are injected. This module never loads writer credentials.
No external dispatch is available unless a private installation explicitly
activates that action. A reserved, uncertain action is never retried.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path
from zoneinfo import ZoneInfo

from digest_svenskalag import details_sha256, _adapter
from direct_ical import read_source as read_direct_ical
from family_rsvp import Hold, Invitation, Journal, _binding, _write
from family_calendar import (UnclassifiedSource, activity_from_event,
                             load_config as load_family, with_approved_texts)
from gmail_sent import GmailSentVerifier, _header, _address
from google_readonly import (read_gmail, read_calendars, load_config as load_google,
                             _private_file)
from private_access import load_owner, require_real_owner
from sportadmin_adapter import (parse_invitation as parse_sportadmin,
                                load_config as load_sportadmin, SportAdminProvider,
                                validate_invitation as valid_sportadmin)
from svenskalag_adapter import (parse_invitation as parse_svenskalag,
                                 load_config as load_svenskalag, BrowserProvider,
                                 validate_invitation as valid_svenskalag)
from provider_browser import PlaywrightPageFactory, SportAdminBrowser


JOBS = frozenset({'collect', 'family', 'digest'})


@dataclass(frozen=True, repr=False)
class Installation:
    mode: str
    timezone: str
    sender: str
    recipient: str
    form_base: str
    schedules: dict[str, str]
    writes: dict[str, bool]
    components: dict[str, str]
    children: tuple[tuple[str, str], ...]
    credentials: dict[str, str]
    provider_inspection: bool = True
    communication_language: str = 'en'

    def enabled(self, action: str) -> bool:
        return self.mode == 'active' and self.writes.get(action) is True


def load_installation(path: Path) -> Installation:
    """One private, strict install file; no credentials or personal links in it."""
    path = Path(path)
    try:
        if (path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077
                or path.parent.is_symlink() or path.parent.stat().st_mode & 0o077):
            raise ValueError
        value = json.loads(path.read_text())
        if (type(value) is not dict or set(value) - {'provider_inspection', 'communication_language'} != {'schema', 'mode', 'timezone',
                'digest', 'schedules', 'writes', 'components', 'children', 'credentials'} or value['schema'] != 1
                or value['mode'] not in {'demo', 'read_only', 'active'}):
            raise ValueError
        language = value.get('communication_language', 'en')
        if language not in ('en', 'sv'):
            raise ValueError
        provider_inspection = value.get('provider_inspection', True)
        if type(provider_inspection) is not bool or (not provider_inspection and value['mode'] != 'read_only'):
            raise ValueError
        ZoneInfo(value['timezone'])
        digest = value['digest']
        digest_keys = {'sender', 'recipient', 'form_base'}
        base_digest = set(digest) - {'recipients', 'delivery'} if type(digest) is dict else set()
        if (type(digest) is not dict or base_digest not in ((digest_keys,)
                if provider_inspection else ({'sender'}, digest_keys))
                or not _address(digest['sender'])
                or (base_digest == digest_keys and (not _address(digest['recipient'])
                    or not isinstance(digest['form_base'], str)
                    or not re.fullmatch(r'https://[A-Za-z0-9.-]+(?:/[A-Za-z0-9_-]+)*', digest['form_base'])))):
            raise ValueError
        if (value['mode'] == 'active' and set(digest) != base_digest
                or 'delivery' in digest and digest['delivery'] != 'family'
                or 'recipients' in digest and (type(digest['recipients']) is not list
                    or len(digest['recipients']) > 2
                    or len(set(digest['recipients'])) != len(digest['recipients'])
                    or any(type(item) is not str or _address(item) != item.casefold()
                           for item in digest['recipients']))):
            raise ValueError
        schedules, writes = value['schedules'], value['writes']
        if (type(schedules) is not dict or set(schedules) != JOBS
                or any(not isinstance(t, str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', t)
                       for t in schedules.values())
                or type(writes) is not dict
                or set(writes) != {'gmail_send', 'provider_save', 'calendar_write'}
                or any(type(v) is not bool for v in writes.values())
                or value['mode'] != 'active' and any(writes.values())):
            raise ValueError
        components = value['components']
        component_keys = ({'google','svenskalag','sportadmin','family','owner'}
                          if provider_inspection else {'google','family'})
        if (type(components) is not dict or set(components) not in ((component_keys,)
                if provider_inspection else ({'google','family'}, component_keys | {'svenskalag','sportadmin','owner'}))
                or any(not isinstance(v,str) or not re.fullmatch(r'[a-z][a-z0-9_-]{1,40}\.json',v)
                       for v in components.values()) or len(set(components.values())) != len(components)):
            raise ValueError
        children = value['children']
        if (type(children) is not list or not 1 <= len(children) <= 20
                or any(type(c) is not dict or set(c) != {'id','name'}
                       or not isinstance(c['id'],str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,60}',c['id'])
                       or not isinstance(c['name'],str) or not 1 <= len(c['name'].strip()) <= 100
                       for c in children)
                or len({c['id'] for c in children}) != len(children)):
            raise ValueError
        credentials = value['credentials']
        credential_keys = ({'google_reader_token','gmail_sender_token',
                'calendar_writer_token','svenskalag_session','sportadmin_session'}
                if provider_inspection else {'google_reader_token'})
        if (type(credentials) is not dict or set(credentials) not in ((credential_keys,)
                if provider_inspection else ({'google_reader_token'},
                                             credential_keys | {'gmail_sender_token',
                'calendar_writer_token','svenskalag_session','sportadmin_session'}))
                or any(not isinstance(v,str) or not re.fullmatch(r'[a-z][a-z0-9_-]{1,50}\.json',v)
                       for v in credentials.values())
                or len(set(credentials.values())) != len(credentials)):
            raise ValueError
        if value['mode'] == 'active' and (digest['sender'].endswith('@example.invalid')
                or digest['recipient'].endswith('@example.invalid')
                or '.example.invalid' in digest['form_base']):
            raise ValueError
        return Installation(value['mode'], value['timezone'], digest['sender'],
                            digest.get('recipient',''), digest.get('form_base',''), schedules, writes, components,
                            tuple((c['id'],c['name']) for c in children), credentials, provider_inspection,
                            language)
    except (OSError, ValueError, KeyError, TypeError):
        raise Hold('INSTALLATION_CONFIG_INVALID') from None


def load_family_bundle(root: Path):
    root = Path(root)
    installation = load_installation(root / 'installation.json')
    names = installation.components
    google = load_google(root / names['google'])
    sv = load_svenskalag(root / names['svenskalag']) if installation.provider_inspection else None
    sp = load_sportadmin(root / names['sportadmin']) if installation.provider_inspection else None
    family = with_approved_texts(replace(load_family(root / names['family']),
        communication_language=installation.communication_language),
        root / 'family-approved-text.json')
    children = dict(installation.children)
    if (not all(c.timezone == installation.timezone for c in ((sv, sp, family)
            if installation.provider_inspection else (family,)))
            or google.account != installation.sender
            or (installation.provider_inspection and any(t.child_id not in children
                    or t.child_name != children[t.child_id] for t in (*sv.teams, *sp.teams)))
            or any(r.child_id not in children or r.calendar_id not in dict(google.calendars)
                   for r in family.sources)
            or (installation.provider_inspection and any(
                r.team_id is not None and not any(
                    t.team_id == r.team_id and t.child_id == r.child_id
                    for t in (sv.teams if r.provider == 'Svenskalag' else
                              sp.teams if r.provider == 'SportAdmin' else ()))
                for r in family.sources))
            or any(not set(r.child_ids) <= set(children) for r in family.calendar_only_sources)
            or (installation.provider_inspection and (
                not {'Svenskalag','SportAdmin'} <= {provider for provider, _ in google.sources}
                or any(('SportAdmin',t.sender) not in google.sources for t in sp.teams)))):
        raise Hold('INSTALLATION_BINDING_INVALID')
    if installation.mode == 'active':
        require_real_owner(load_owner(root / names['owner']))
    return installation, google, sv, sp, family


def provider_for_installation(installation: Installation, root: Path, sv, sp):
    """Choose the already staged provider adapter from exact invitation identity."""
    root = Path(root)
    def read_state(key):
        path = root / installation.credentials[key]
        return None if (installation.mode == 'read_only' and not path.exists()
                        and not path.is_symlink()) else path

    def provider_for(invitation):
        sv_ok, sp_ok = valid_svenskalag(sv, invitation), valid_sportadmin(sp, invitation)
        if sv_ok == sp_ok:
            raise Hold('FORM_PROVIDER_AMBIGUOUS')
        if sv_ok:
            team = next(t for t in sv.teams if t.team_id == invitation.team_id)
            if installation.mode == 'active' and not team.route_prefix:
                raise Hold('PERSONAL_ROUTE_UNVERIFIED')
            session = read_state('svenskalag_session')
            browser = BrowserProvider(sv, PlaywrightPageFactory(
                team.hosts, storage_state=session, read_only=installation.mode == 'read_only',
                allow_read_resources=installation.mode == 'read_only'),
                require_route_prefix=installation.mode != 'read_only')
        else:
            team = next(t for t in sp.teams if t.team_id == invitation.team_id)
            session = read_state('sportadmin_session')
            browser = SportAdminProvider(sp, SportAdminBrowser(sp,
                PlaywrightPageFactory(team.hosts, storage_state=session,
                                      read_only=installation.mode == 'read_only')))
        return GuardedProvider(browser, installation)
    return provider_for


GMAIL_SEND_SCOPE = 'https://www.googleapis.com/auth/gmail.send'
CALENDAR_WRITE_SCOPE = 'https://www.googleapis.com/auth/calendar.events'


def load_writer_services(installation: Installation, root: Path, *,
                         credential_type=None, request_type=None, builder=None):
    """Reuse the existing Google credential pattern with separate exact grants."""
    if installation.mode != 'active':
        raise Hold('WRITER_MODE_DISABLED')
    if credential_type is None:
        from google.oauth2.credentials import Credentials as credential_type
    if request_type is None:
        from google.auth.transport.requests import Request as request_type
    if builder is None:
        from googleapiclient.discovery import build as builder
    services = {}
    for name, scope, api, version in (
            ('gmail_sender_token',GMAIL_SEND_SCOPE,'gmail','v1'),
            ('calendar_writer_token',CALENDAR_WRITE_SCOPE,'calendar','v3')):
        if not installation.enabled('gmail_send' if api == 'gmail' else 'calendar_write'):
            continue
        path = Path(root) / installation.credentials[name]
        _private_file(path)
        try:
            credential = credential_type.from_authorized_user_file(str(path), [scope])
            granted = getattr(credential,'granted_scopes',None) or getattr(credential,'scopes',None)
            if granted is None or set(granted) != {scope}:
                raise Hold('WRITER_SCOPE_INVALID')
            if credential.expired and credential.refresh_token:
                credential.refresh(request_type())
            if not credential.valid:
                raise Hold('WRITER_CREDENTIAL_UNAVAILABLE')
            services[api] = builder(api,version,credentials=credential,cache_discovery=False)
        except Hold:
            raise
        except Exception:
            raise Hold('WRITER_CREDENTIAL_UNAVAILABLE') from None
    return services


def due_jobs(config: Installation, now: datetime) -> tuple[str, ...]:
    if now.tzinfo is None:
        raise Hold('CLOCK_UNVERIFIED')
    local = now.astimezone(ZoneInfo(config.timezone))
    minute = local.strftime('%H:%M')
    return tuple(job for job in ('collect', 'family', 'digest')
                 if config.schedules[job] == minute)


def run_due_once(config: Installation, now: datetime, journal_root: Path, handlers: dict,
                 *, jobs_override: tuple[str, ...] | None = None):
    """Reserve each scheduled job durably before dispatch; no automatic retry."""
    root = Path(journal_root)
    if (root.is_symlink() or not root.is_dir() or root.stat().st_mode & 0o077
            or set(handlers) != JOBS):
        raise Hold('SCHEDULE_UNVERIFIED')
    if jobs_override is not None and (jobs_override != ('family',)
            or config.mode != 'read_only' or any(config.writes.values())):
        raise Hold('SCHEDULE_OVERRIDE_INVALID')
    day = now.astimezone(ZoneInfo(config.timezone)).date().isoformat()
    results = {}
    for job in (jobs_override if jobs_override is not None else due_jobs(config, now)):
        marker = root / f'schedule-{day}-{job}.json'
        try:
            fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            raise Hold('SCHEDULE_NO_RETRY') from None
        with os.fdopen(fd, 'w') as stream:
            json.dump({'schema': 1, 'job': job, 'day': day, 'phase': 'DISPATCH_RESERVED'}, stream)
            stream.flush(); os.fsync(stream.fileno())
        dirfd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(dirfd)
        finally: os.close(dirfd)
        try:
            results[job] = handlers[job]()
            _write(marker, {'schema': 1, 'job': job, 'day': day, 'phase': 'COMMITTED'})
        except Exception:
            raise Hold('SCHEDULE_UNCERTAIN_NO_RETRY') from None
    return results


def collect_sources(gmail, calendar, google_config, family_config,
                    svenskalag_config, sportadmin_config, *, now: datetime,
                    authenticated_message, provider_inspection=True,
                    unclassified_out: list[UnclassifiedSource] | None = None,
                    unclassified_details_out: list[dict] | None = None,
                    source_reads_out: dict[str, str] | None = None,
                    direct_presence_out: dict[str, tuple[str, ...]] | None = None,
                    direct_reader=None, include_calendar_only=True):
    """Fail closed unless mail transport independently authenticates each candidate."""
    candidates = read_gmail(gmail, google_config) if provider_inspection else ()
    invitations = []
    # Without provider inspection no personal invitation can be accepted;
    # Family calendar collection does not depend on Gmail coverage.
    for row in candidates:
        try:
            stamp = datetime.fromtimestamp(int(row['internal_date']) / 1000, timezone.utc)
            provider = row['provider']
            sender = row['sender']
            parser, config = ((parse_svenskalag, svenskalag_config) if provider == 'Svenskalag'
                              else (parse_sportadmin, sportadmin_config))
            # Parse provisionally. No candidate escapes until the independent
            # exact personal provider page is checked by the caller.
            invitation = parser(config, sender=sender, subject=row['subject'],
                                html=row['html'], authenticated=True,
                                received_at=stamp)
            if authenticated_message(row['message_id'], provider, sender, invitation) is not True:
                raise Hold('SENDER_UNVERIFIED')
            invitations.append(invitation)
        except Hold:
            raise
        except Exception:
            raise Hold('GMAIL_INVITATION_UNVERIFIED') from None
    if len({i.question_id for i in invitations}) != len(invitations):
        raise Hold('INVITATION_DUPLICATE')
    try:
        events = read_calendars(calendar, google_config, now=now)
    except Exception:
        if source_reads_out is not None:
            source_reads_out['google_calendar'] = 'failed'
        raise
    if source_reads_out is not None:
        source_reads_out['google_calendar'] = 'complete'
    activities = []
    seen_identities = set()
    for row in events:
        if row['calendar_id'] not in {r.calendar_id for r in family_config.sources}:
            if unclassified_out is not None:
                raise Hold('FAMILY_SOURCE_UNCONFIGURED')
            continue
        identity = (row['calendar_id'], row['event_id'])
        if identity in seen_identities:
            raise Hold('SOURCE_DUPLICATE')
        seen_identities.add(identity)
        classified = activity_from_event(family_config, row['calendar_id'], {
            'id': row['event_id'], 'iCalUID': row['ical_uid'], 'status': row['status'],
            'summary': row['summary'], 'start': row['start'], 'end': row['end'],
            'location': row['location'], 'description': row.get('description', '')},
            allow_unclassified=unclassified_out is not None)
        if isinstance(classified, UnclassifiedSource):
            unclassified_out.append(classified)
            if unclassified_details_out is not None:
                unclassified_details_out.append({'source': classified,
                                                 'event': row})
        else:
            activities.append(classified)
    if len({a.identity for a in activities}) != len(activities):
        raise Hold('SOURCE_DUPLICATE')
    if include_calendar_only:
        for source in family_config.calendar_only_sources:
            key = 'calendar_only:' + source.source_id
            try:
                collection = (direct_reader or read_direct_ical)(
                    family_config, source.source_id, now=now)
                if collection.complete is not True:
                    if source_reads_out is not None:
                        source_reads_out[key] = 'incomplete'
                    raise Hold('FAMILY_SOURCE_INCOMPLETE')
                activities.extend(collection.activities)
                if direct_presence_out is not None:
                    direct_presence_out[source.source_id] = tuple(sorted(set(
                        collection.present_identities) |
                        {item.identity for item in collection.activities}))
                if source_reads_out is not None:
                    source_reads_out[key] = 'complete'
            except Hold as error:
                if source_reads_out is not None:
                    source_reads_out[key] = ('failed' if str(error) in {
                        'ICAL_FETCH_INCOMPLETE', 'ICAL_SOURCE_UNCONFIGURED'} else 'incomplete')
                raise
            except Exception:
                if source_reads_out is not None:
                    source_reads_out[key] = 'failed'
                raise Hold('ICAL_SOURCE_READ_FAILED') from None
    if len({a.identity for a in activities}) != len(activities):
        raise Hold('SOURCE_DUPLICATE')
    return tuple(invitations), tuple(activities)


def verified_no_bindings(sources, invitations, bindings, rsvp_journal):
    """Only an explicit exact source/question link may drive Family cancellation."""
    result = {}
    source_map = {s.identity: s for s in sources}
    invite_map = {i.question_id: i for i in invitations}
    if len(source_map) != len(sources) or len(invite_map) != len(invitations):
        raise Hold('NO_BINDING_AMBIGUOUS')
    for value in bindings:
        if not isinstance(value, dict) or set(value) != {'source_identity','source_ical_uid',
                'question_id','child_id','activity','starts_at','location'}:
            raise Hold('NO_BINDING_UNVERIFIED')
        source = source_map.get(value['source_identity'])
        inv = invite_map.get(value['question_id'])
        if (source is None or inv is None or source.identity in result
                or source.ical_uid != value['source_ical_uid']
                or source.child_id != inv.child_id or source.child_id != value['child_id']
                or source.activity != inv.activity or source.activity != value['activity']
                or source.start != inv.starts_at
                or source.start.isoformat() != value['starts_at']
                or source.location != inv.location or source.location != value['location']):
            raise Hold('NO_BINDING_UNVERIFIED')
        record = rsvp_journal.read(inv)
        if (not isinstance(record, dict) or record.get('phase') != 'COMMITTED'
                or record.get('submission_diagnostic') != 'VERIFIED_COMMITTED'
                or record.get('decision') != 'NO'):
            raise Hold('NO_BINDING_UNVERIFIED')
        result[source.identity] = inv
    return result


class GuardedProvider:
    """Read in every mode; dispatch only with private provider-save activation."""
    def __init__(self, provider, installation: Installation):
        self.provider, self.installation = provider, installation
    def inspect(self, invitation):
        return self.provider.inspect(invitation)
    def readback(self, invitation):
        return self.provider.readback(invitation)
    def save(self, invitation, decision, before, *, comment, checkpoint):
        if not self.installation.enabled('provider_save'):
            raise Hold('PROVIDER_SAVE_DISABLED')
        return self.provider.save(invitation, decision, before, comment=comment, checkpoint=checkpoint)


class GoogleFamilyTransport:
    """Google-shaped Calendar adapter; reader and writer are separate injected clients."""
    def __init__(self, config, reader, writer, *, installation: Installation, maximum=250):
        self.config, self.reader, self.writer = config, reader, writer
        self.installation, self.maximum = installation, maximum
        if reader is writer or not 1 <= maximum <= 250:
            raise Hold('FAMILY_CLIENTS_UNVERIFIED')

    def list_events(self):
        # The destination must include all history, including cancelled events.
        # Forty pages bound the read to at most 10,000 requested events; a
        # continuation beyond that limit is HOLD, never a partial inventory.
        parameters = {'calendarId': self.config.family_calendar_id,
            'maxResults': self.maximum, 'singleEvents': True, 'showDeleted': True,
            'fields': 'items(id,etag,status,summary,start,end,location,description,attendees,extendedProperties),nextPageToken'}
        rows, seen_tokens, seen_ids, token = [], set(), set(), None
        for page in range(40):
            kwargs = {**parameters, **({'pageToken': token} if token is not None else {})}
            response = self.reader.events().list(**kwargs).execute(num_retries=0)
            if not isinstance(response, dict):
                raise Hold('FAMILY_DESTINATION_INCOMPLETE')
            events = response.get('items', [])
            if not isinstance(events, list) or len(events) > self.maximum:
                raise Hold('FAMILY_DESTINATION_INCOMPLETE')
            for event in events:
                if (not isinstance(event, dict) or not isinstance(event.get('id'), str)
                        or not event['id'] or event['id'] in seen_ids
                        or ('start' in event and not isinstance(event['start'], dict))):
                    raise Hold('FAMILY_DESTINATION_INCOMPLETE')
                seen_ids.add(event['id'])
                rows.append({**event, 'status': event.get('status', 'confirmed'),
                             'location': event.get('location', ''),
                             'calendar_id': self.config.family_calendar_id})
            next_token = response.get('nextPageToken')
            if next_token is None:
                return tuple(rows)
            if (not isinstance(next_token, str) or not next_token
                    or next_token in seen_tokens or page == 39):
                raise Hold('FAMILY_DESTINATION_INCOMPLETE')
            seen_tokens.add(next_token)
            token = next_token
        raise Hold('FAMILY_DESTINATION_INCOMPLETE')

    def get_exact(self, event_id):
        try:
            value = self.reader.events().get(calendarId=self.config.family_calendar_id,
                                             eventId=event_id).execute(num_retries=0)
            return ({**value, 'calendar_id': self.config.family_calendar_id}
                    if isinstance(value, dict) and value.get('id') == event_id else None)
        except Exception:
            raise Hold('FAMILY_EXACT_READ_UNAVAILABLE') from None

    def _write(self, method, *, if_match=None, **kwargs):
        if not self.installation.enabled('calendar_write'):
            raise Hold('CALENDAR_WRITE_DISABLED')
        try:
            request = method(calendarId=self.config.family_calendar_id, **kwargs)
            if if_match is not None:
                request.headers['If-Match'] = if_match
            request.execute(num_retries=0)
        except Exception:
            raise Hold('FAMILY_DISPATCH_UNCERTAIN') from None

    def create_once(self, event_id, payload):
        self._write(self.writer.events().insert, body={'id': event_id, **payload}, sendUpdates='all')

    def update_exact(self, event_id, etag, payload):
        self._write(self.writer.events().patch, eventId=event_id, body=payload,
                    if_match=etag, sendUpdates='all')

    def cancel_exact(self, event_id, etag):
        self._write(self.writer.events().patch, eventId=event_id,
                    body={'status': 'cancelled'}, if_match=etag, sendUpdates='all')


def send_digest_once(config: Installation, invitations: tuple[Invitation, ...],
                     provider_names: tuple[str, ...], gmail_writer, sent_reader,
                     root: Path, *, now: datetime, token: str,
                     provider_configs: dict, provider_for):
    """Reserve before one Gmail send; publish SENT only after independent readback."""
    root = Path(root)
    if (not config.enabled('gmail_send') or root.is_symlink() or not root.is_dir()
            or root.stat().st_mode & 0o077 or gmail_writer is sent_reader
            or now.tzinfo is None or not re.fullmatch(r'[A-Za-z0-9_-]{24,128}', token)
            or not invitations or len(invitations) != len(provider_names)
            or set(provider_configs) != {'Svenskalag','SportAdmin'}
            or len({i.question_id for i in invitations}) != len(invitations)):
        raise Hold('DIGEST_SEND_DISABLED_OR_UNVERIFIED')
    day = now.astimezone(ZoneInfo(config.timezone)).date().isoformat()
    final = root / f'digest-{day}.json'
    token_path = root / f'digest-{day}.token.json'
    invitation_path = root / f'digest-{day}.invitations.json'
    if final.exists() or final.is_symlink():
        raise Hold('DIGEST_NO_RETRY')
    form_url = config.form_base + '/form/' + token
    message = EmailMessage()
    message['From'] = config.sender; message['To'] = config.recipient
    message['Subject'] = 'Family Activity Digest'
    message['Message-ID'] = make_msgid(domain=config.sender.split('@')[1])
    lines = [f'{inv.child_name}: {inv.activity} ({inv.starts_at.isoformat()})'
             for inv in invitations]
    message.set_content('\n'.join(lines) + '\nSvara privat: ' + form_url)
    message.add_alternative('<ul>' + ''.join('<li>' + html.escape(line) + '</li>'
                            for line in lines) + '</ul><p><a href="'
                            + html.escape(form_url, quote=True)
                            + '">Svara privat</a></p>', subtype='html')
    raw = message.as_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    rows = []
    for n, (inv, provider) in enumerate(zip(invitations, provider_names)):
        if (provider not in provider_configs or _adapter(provider_configs[provider], inv) != (provider, True)
                or now >= min(inv.deadline, inv.starts_at)):
            raise Hold('DIGEST_INVITATION_UNVERIFIED')
        observed = provider_for(inv).inspect(inv)
        if observed.status != 'PENDING' or not observed.controls:
            raise Hold('DIGEST_PROVIDER_STATUS_UNVERIFIED')
        rows.append({'ref': f'row-{n+1}', 'section': 'RESPONSE', 'provider': provider,
                     'provider_status': 'PENDING',
                     'form_token_sha256': hashlib.sha256(token.encode()).hexdigest(),
                     'questions': [{'question_id': inv.question_id, 'identity': inv.identity,
                                    'details_sha256': details_sha256(inv)}]})
    reserved = {'schema': 1, 'phase': 'DISPATCH_RESERVED', 'kind': 'FAMILY_DIGEST_RESPONSE',
                'digest_id': 'D-' + digest, 'mime_sha256': digest, 'sender': config.sender,
                'recipient': config.recipient, 'subject': str(message['Subject']),
                'form_token_sha256': hashlib.sha256(token.encode()).hexdigest(), 'rows': rows}
    # One shared per-invitation journal also blocks repeat requests across days.
    requests = Journal(root)
    with requests.locked():
        if any(requests.read(inv) is not None for inv in invitations):
            raise Hold('DIGEST_QUESTION_ALREADY_REQUESTED')
        # Exclusive publication: never overwrite an earlier attempt, including a crash marker.
        fd = os.open(final, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as stream:
            json.dump(reserved, stream, sort_keys=True); stream.flush(); os.fsync(stream.fileno())
        dirfd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(dirfd)
        finally: os.close(dirfd)
        # All markers are durable before the sole Gmail attempt.
        for inv in invitations:
            requests.put(inv, {**_binding(inv), 'phase': 'REQUEST_RESERVED',
                               'request_manifest': final.name})
    try:
        _write(token_path, {'schema':1,'token':token})
        _write(invitation_path, {'schema':1,'rows':[{'provider':provider,
            'child_id':inv.child_id,'child_name':inv.child_name,'team_id':inv.team_id,
            'activity':inv.activity,'starts_at':inv.starts_at.isoformat(),
            'location':inv.location,'deadline':inv.deadline.isoformat(),
            'personal_url':inv.personal_url,'identity':inv.identity,
            'question_id':inv.question_id} for inv,provider in zip(invitations,provider_names)]})
        receipt = gmail_writer.users().messages().send(userId='me', body={
            'raw': base64.urlsafe_b64encode(raw).decode()}).execute(num_retries=0)
        if (not isinstance(receipt, dict) or not isinstance(receipt.get('id'), str)
                or not isinstance(receipt.get('threadId'), str)):
            raise Hold('DIGEST_SEND_UNCERTAIN')
        observed = sent_reader.users().messages().get(userId='me', id=receipt['id'],
                                                       format='full').execute(num_retries=0)
        headers = observed.get('payload', {}).get('headers', [])
        rfc = _header(headers, 'Message-ID')
        sent_at = datetime.fromtimestamp(int(observed['internalDate']) / 1000, timezone.utc)
        if (observed.get('id') != receipt['id'] or observed.get('threadId') != receipt['threadId']
                or 'SENT' not in observed.get('labelIds', []) or not rfc
                or _address(_header(headers, 'From')) != config.sender
                or _address(_header(headers, 'To')) != config.recipient
                or _header(headers, 'Subject') != reserved['subject']):
            raise Hold('DIGEST_SENT_MISMATCH')
        candidate = root / f'digest-candidate-{day}.json'
        sent = {**reserved, 'phase': 'SENT', 'sent_id': receipt['id'],
                'gmail_id': receipt['id'], 'thread_id': receipt['threadId'],
                'rfc_message_id': rfc, 'sent_at': sent_at.isoformat()}
        _write(candidate, sent)
        GmailSentVerifier(sent_reader, sender=config.sender, recipient=config.recipient,
                          form_base=config.form_base).verify(
            candidate, hashlib.sha256(candidate.read_bytes()).hexdigest(), token)
        _write(final, sent)
        with requests.locked():
            for inv in invitations:
                marker = requests.read(inv)
                if (not isinstance(marker, dict) or marker.get('phase') != 'REQUEST_RESERVED'
                        or marker.get('request_manifest') != final.name):
                    raise Hold('DIGEST_REQUEST_JOURNAL_CHANGED')
                requests.put(inv, {**marker, 'phase': 'REQUEST_SENT',
                                   'sent_id': receipt['id']})
        return final, hashlib.sha256(final.read_bytes()).hexdigest()
    except Exception:
        raise Hold('DIGEST_SEND_UNCERTAIN_NO_RETRY') from None


def load_sent_bundle(root: Path, day: str):
    """Rebuild mobile inputs only from private files bound to one SENT manifest."""
    root = Path(root)
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
        raise Hold('DIGEST_BUNDLE_UNVERIFIED')
    files = [root / f'digest-{day}{suffix}' for suffix in
             ('.json','.token.json','.invitations.json')]
    if (root.is_symlink() or not root.is_dir() or root.stat().st_mode & 0o077
            or any(p.is_symlink() or not p.is_file() or p.stat().st_mode & 0o077 for p in files)):
        raise Hold('DIGEST_BUNDLE_UNVERIFIED')
    try:
        manifest, private_token, private_invitations = (json.loads(p.read_text()) for p in files)
        if (manifest.get('phase') != 'SENT' or manifest.get('kind') != 'FAMILY_DIGEST_RESPONSE'
                or private_token.get('schema') != 1 or private_invitations.get('schema') != 1):
            raise ValueError
        token = private_token['token']
        if (not isinstance(token,str) or hashlib.sha256(token.encode()).hexdigest() != manifest['form_token_sha256']):
            raise ValueError
        rows = private_invitations['rows']
        response = [r for r in manifest['rows'] if r.get('section') == 'RESPONSE']
        if len(rows) != len(response) or not rows:
            raise ValueError
        invitations, providers = [], []
        for row, sent_row in zip(rows,response):
            provider = row['provider']
            if provider != sent_row['provider'] or provider not in {'Svenskalag','SportAdmin'}:
                raise ValueError
            inv = Invitation(row['child_id'],row['child_name'],row['team_id'],
                             row['activity'],datetime.fromisoformat(row['starts_at']),
                             row['location'],datetime.fromisoformat(row['deadline']),
                             row['personal_url'],row['identity'],row['question_id'])
            if (inv.starts_at.tzinfo is None or inv.deadline.tzinfo is None
                    or sent_row['questions'] != [{'question_id':inv.question_id,
                        'identity':inv.identity,'details_sha256':details_sha256(inv)}]):
                raise ValueError
            invitations.append(inv);providers.append(provider)
        if len({i.question_id for i in invitations}) != len(invitations):
            raise ValueError
        return files[0], hashlib.sha256(files[0].read_bytes()).hexdigest(), token, tuple(invitations), tuple(providers)
    except (OSError,ValueError,KeyError,TypeError,AttributeError):
        raise Hold('DIGEST_BUNDLE_UNVERIFIED') from None
