"""Opt-in, single-attempt delivery of the shared read-only Family Digest.

Adapted from private A03 B73's day reservation, Gmail send, Sent readback and
NO_RETRY flow. Official RSVP remains a separate, unavailable input here.
"""
from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import json
import os
import stat
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import format_datetime, getaddresses, make_msgid
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

from family_decisions import ReviewRequired, _private_dir, _private_json
from family_digest_preview import build, render_html, render_text
from gmail_sent import _address, _header


SEND_SCOPE = 'https://www.googleapis.com/auth/gmail.send'
READ_SCOPE = 'https://www.googleapis.com/auth/gmail.readonly'


class DeliveryHold(RuntimeError):
    """Value-free refusal; transport details and private MIME are never logged."""


def _private_file(path: Path) -> Path:
    path = Path(path).expanduser().absolute()
    _private_dir(path.parent)
    if path.is_symlink() or not path.is_file():
        raise DeliveryHold('PRIVATE_FILE_REQUIRED')
    info = path.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
        raise DeliveryHold('PRIVATE_FILE_REQUIRED')
    return path


def _addresses(values) -> tuple[str, ...]:
    if (type(values) is not list or not values or
            any(type(value) is not str or _address(value) != value for value in values) or
            len(set(values)) != len(values)):
        raise DeliveryHold('RECIPIENT_CONFIG_INVALID')
    return tuple(values)


def load_config(path: Path) -> dict:
    """Load private, explicit opt-in routing; no installation enables sending."""
    try:
        data = _private_json(_private_file(path))
        if set(data) != {'schema', 'enabled', 'daily_digest', 'rsvp', 'gmail'} or data['schema'] != 1:
            raise ValueError
        if type(data['enabled']) is not bool:
            raise ValueError
        daily, rsvp, gmail = data['daily_digest'], data['rsvp'], data['gmail']
        if (set(daily) != {'recipients', 'max_preview_age_hours'} or
                set(rsvp) != {'recipients'} or
                set(gmail) != {'sender', 'send_token', 'sent_reader_token'}):
            raise ValueError
        digest_recipients, rsvp_recipients = _addresses(daily['recipients']), _addresses(rsvp['recipients'])
        # Current official RSVP bridge has one response owner; this module never sends OSA mail.
        if len(rsvp_recipients) != 1 or rsvp_recipients[0] not in digest_recipients:
            raise ValueError
        if (type(daily['max_preview_age_hours']) not in (int, float) or
                not 0 < daily['max_preview_age_hours'] <= 48 or
                type(gmail['sender']) is not str or _address(gmail['sender']) != gmail['sender']):
            raise ValueError
        if (type(gmail['send_token']) is not str or
                type(gmail['sent_reader_token']) is not str or
                not gmail['send_token'].startswith('/') or
                not gmail['sent_reader_token'].startswith('/') or
                gmail['send_token'] == gmail['sent_reader_token']):
            raise ValueError
        return data
    except (OSError, ValueError, TypeError, KeyError, ReviewRequired, DeliveryHold):
        raise DeliveryHold('DELIVERY_CONFIG_INVALID') from None


def _readable_addresses(value: str | None) -> tuple[str, ...]:
    if value is None:
        return ()
    parsed = getaddresses([value])
    addresses = tuple(_address(address) for _, address in parsed)
    return addresses if addresses and all(addresses) and len(set(addresses)) == len(addresses) else ()


def _official_rows(rows) -> tuple[dict, ...]:
    if type(rows) not in (tuple, list):
        raise DeliveryHold('OFFICIAL_RSVP_INVALID')
    seen = set()
    result = []
    for row in rows:
        if (type(row) is not dict or set(row) != {'question_id', 'provider', 'child',
                                                 'activity', 'starts_at', 'status'}
                or row['provider'] not in ('Svenskalag', 'SportAdmin')
                or row['status'] not in ('PENDING', 'YES', 'NO', 'DEADLINE_PASSED')
                or any(type(row[key]) is not str or not row[key]
                       for key in ('question_id', 'child', 'activity', 'starts_at'))
                or row['question_id'] in seen):
            raise DeliveryHold('OFFICIAL_RSVP_INVALID')
        seen.add(row['question_id'])
        result.append(row)
    return tuple(result)


def compose(view: dict, config: dict, now: datetime, *, official_statuses=()) -> EmailMessage:
    recipients = tuple(config['daily_digest']['recipients'])
    if not recipients or len(set(recipients)) != len(recipients):
        raise DeliveryHold('RECIPIENT_CONFIG_INVALID')
    message = EmailMessage()
    message['From'] = config['gmail']['sender']
    message['To'] = recipients[0]
    if len(recipients) > 1:
        message['Cc'] = ', '.join(recipients[1:])
    day = now.astimezone(ZoneInfo(view['zone'])).date().isoformat()
    message['Subject'] = 'Family Daily Digest ' + day
    message['Date'] = format_datetime(now.astimezone(timezone.utc))
    message['Message-ID'] = make_msgid(domain=config['gmail']['sender'].split('@', 1)[1])
    note = ('\nSeparate official RSVP requests and reminders, if configured, go only to '
            'the designated RSVP owner. This Digest does not request another reply.\n')
    official = _official_rows(official_statuses)
    text = render_text(view)
    html = render_html(view)
    if official:
        text = text.replace('Private family planning only. Official RSVP: not shown.',
                            'Family planning is separate from official RSVP below.', 1)
        text = text.replace('Official RSVP: not shown', 'Official RSVP: see separate section below')
        html = html.replace('<p>Private family planning only. Official RSVP: not shown.</p>',
                            '<p>Family planning is separate from official RSVP below.</p>', 1)
        html = html.replace('Official RSVP: not shown',
                            'Official RSVP: see separate section below')
        text += '\nOfficial RSVP — verified provider status\n'
        text += ''.join(f"- {row['provider']} | {row['child']} | {row['activity']} | "
                        f"{row['starts_at']} | {row['status']}\n" for row in official)
        html_rows = ''.join('<li>' + ' | '.join(escape(row[key]) for key in
                            ('provider', 'child', 'activity', 'starts_at', 'status')) + '</li>'
                            for row in official)
        html = html.replace('</body>', '<section><h2>Official RSVP — verified provider status</h2>'
                            '<ul>' + html_rows + '</ul></section></body>', 1)
    text += note
    html = html.replace('</body>',
        '<p>Separate official RSVP requests and reminders, if configured, go only to '
        'the designated RSVP owner. This Digest does not request another reply.</p></body>', 1)
    message.set_content(text, charset='utf-8')
    message.add_alternative(html, subtype='html', charset='utf-8')
    return message


def _sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish(path: Path, record: dict, *, new: bool) -> None:
    """Private durable create-once reservation or atomic phase replacement."""
    _private_dir(path.parent)
    if not new:
        _private_file(path)
    elif path.exists() or path.is_symlink():
        raise DeliveryHold('DIGEST_DAY_ALREADY_ATTEMPTED')
    raw = json.dumps(record, sort_keys=True, separators=(',', ':')).encode()
    temporary = path.parent / ('.' + path.name + '.' + os.urandom(8).hex())
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if new:
            os.link(temporary, path, follow_symlinks=False)
        else:
            os.replace(temporary, path)
        _sync_dir(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _sent_readback(sent: dict, result: dict, record: dict) -> str:
    headers = sent.get('payload', {}).get('headers', [])
    rfc = _header(headers, 'Message-ID')
    if (sent.get('id') != result['id'] or sent.get('threadId') != result['threadId'] or
            'SENT' not in sent.get('labelIds', []) or not rfc or
            _address(_header(headers, 'From')) != record['sender'] or
            _readable_addresses(_header(headers, 'To')) != (record['recipients'][0],) or
            _readable_addresses(_header(headers, 'Cc')) != tuple(record['recipients'][1:]) or
            _header(headers, 'Subject') != record['subject']):
        raise DeliveryHold('DIGEST_SENT_READBACK_FAILED')
    return rfc


def send_once(gmail, sent_reader, *, config: dict, preview: Path, state: Path,
              journal: Path, now: datetime, authorized: bool = False,
              official_statuses=()) -> dict:
    """One Gmail attempt per local day. Any uncertainty leaves a blocking manifest."""
    if authorized is not True or config.get('enabled') is not True:
        raise DeliveryHold('DIGEST_EXPLICIT_AUTHORIZATION_REQUIRED')
    if sent_reader is gmail:
        raise DeliveryHold('DIGEST_READBACK_CLIENT_NOT_SEPARATE')
    if now.tzinfo is None:
        raise DeliveryHold('DIGEST_TIME_INVALID')
    try:
        result_file = _private_file(Path(preview) / 'result.json')
        age_seconds = (now - datetime.fromtimestamp(result_file.stat().st_mtime, timezone.utc)).total_seconds()
        if not 0 <= age_seconds <= config['daily_digest']['max_preview_age_hours'] * 3600:
            raise DeliveryHold('DIGEST_PREVIEW_STALE')
        view = build(Path(preview), Path(state), now)
    except (ReviewRequired, OSError, ValueError):
        raise DeliveryHold('DIGEST_PREVIEW_INVALID') from None
    official = _official_rows(official_statuses)
    message = compose(view, config, now, official_statuses=official)
    raw = message.as_bytes()
    day = now.astimezone(ZoneInfo(view['zone'])).date().isoformat()
    journal = _private_dir(Path(journal))
    lock_fd = os.open(journal / 'send.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        if stat.S_IMODE(os.fstat(lock_fd).st_mode) != 0o600:
            raise DeliveryHold('DIGEST_SEND_LOCK_UNSAFE')
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        path = journal / ('digest-' + day + '.json')
        if path.exists() or path.is_symlink():
            raise DeliveryHold('DIGEST_DAY_ALREADY_ATTEMPTED')
        record = {'schema': 1, 'kind': 'FAMILY_DAILY_DIGEST', 'phase': 'DISPATCH_RESERVED',
                  'day': day, 'sender': config['gmail']['sender'],
                  'recipients': config['daily_digest']['recipients'],
                  'rsvp_recipients': config['rsvp']['recipients'],
                  'official_rsvp': list(official) if official else 'UNAVAILABLE',
                  'subject': str(message['Subject']),
                  'submitted_rfc_message_id': str(message['Message-ID']),
                  'mime_sha256': hashlib.sha256(raw).hexdigest()}
        _publish(path, record, new=True)
        try:
            response = gmail.users().messages().send(userId='me', body={
                'raw': base64.urlsafe_b64encode(raw).decode()}).execute(num_retries=0)
            if not isinstance(response, dict) or not response.get('id') or not response.get('threadId'):
                raise DeliveryHold('DIGEST_SEND_UNCERTAIN')
            sent = sent_reader.users().messages().get(
                userId='me', id=response['id'], format='full').execute(num_retries=0)
            rfc = _sent_readback(sent, response, record)
            record.update(phase='SENT', gmail_id=response['id'], thread_id=response['threadId'],
                          rfc_message_id=rfc)
            _publish(path, record, new=False)
            if _private_json(path) != record:
                raise DeliveryHold('DIGEST_MANIFEST_READBACK_FAILED')
            return record
        except Exception:
            raise DeliveryHold('DIGEST_SEND_UNCERTAIN_NO_RETRY') from None
    finally:
        os.close(lock_fd)


def _gmail_service(token: Path, scope: str):
    """Reuse A03's exact-scope, in-memory refresh and no-new-OAuth pattern."""
    token = _private_file(token)
    try:
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build as google_build
        credentials = Credentials.from_authorized_user_file(str(token))
        if set(credentials.scopes or ()) != {scope} or (credentials.granted_scopes is not None and
                                                       set(credentials.granted_scopes) != {scope}):
            raise ValueError
        if credentials.expired and credentials.refresh_token:
            credentials.refresh(Request())
        if (not credentials.valid or set(credentials.scopes or ()) != {scope} or
                (credentials.granted_scopes is not None and
                 set(credentials.granted_scopes) != {scope})):
            raise ValueError
        return google_build('gmail', 'v1', credentials=credentials, cache_discovery=False)
    except Exception:
        raise DeliveryHold('GMAIL_CREDENTIAL_UNAVAILABLE') from None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Opt-in one-attempt Family Daily Digest delivery')
    for name in ('config', 'preview', 'state', 'journal'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        if not args.execute:
            print('PASS config=' + ('enabled' if config['enabled'] else 'disabled') + ' external_writes=0')
            return 0
        if not config['enabled']:
            raise DeliveryHold('DIGEST_DISABLED')
        gmail = _gmail_service(Path(config['gmail']['send_token']), SEND_SCOPE)
        reader = _gmail_service(Path(config['gmail']['sent_reader_token']), READ_SCOPE)
        result = send_once(gmail, reader, config=config, preview=args.preview, state=args.state,
                           journal=args.journal, now=datetime.now(timezone.utc), authorized=True)
    except (DeliveryHold, ReviewRequired, OSError, ValueError) as error:
        code = str(error) if isinstance(error, DeliveryHold) else 'DIGEST_PRE_GMAIL_HOLD'
        parser.exit(2, 'HOLD ' + code + '\n')
    print('PASS phase=' + result['phase'] + ' day=' + result['day'])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
