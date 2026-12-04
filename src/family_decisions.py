"""Private family planning choices for one immutable, complete Family preview.

No provider, Calendar, OSA, or Family writer is imported here.
"""
from __future__ import annotations

import argparse
import hashlib
from datetime import datetime
from html import escape
from http import HTTPStatus
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile
from urllib.parse import parse_qs
from wsgiref.simple_server import make_server
from zoneinfo import ZoneInfo

CHOICES = ('Plan to attend', 'Not attending', 'Decide later')
PROJECT = Path(__file__).resolve().parents[1]


class ReviewRequired(ValueError):
    pass


def _private_dir(path: Path) -> Path:
    path = Path(path).expanduser().absolute()
    if (path.is_symlink() or not path.is_dir() or
            stat.S_IMODE(path.stat().st_mode) & 0o077):
        raise ReviewRequired('PRIVATE_DIRECTORY_REQUIRED')
    return path


def _private_json(path: Path) -> dict:
    if (path.is_symlink() or not path.is_file() or
            stat.S_IMODE(path.stat().st_mode) & 0o077):
        raise ReviewRequired('PRIVATE_FILE_REQUIRED')
    value = json.loads(path.read_text(encoding='utf-8'))
    if type(value) is not dict:
        raise ReviewRequired('PRIVATE_DATA_INVALID')
    return value


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                            separators=(',', ':')).encode()).hexdigest()


def _row(category: str, item: dict) -> dict:
    if category == 'personal':
        children = item.get('child_ids')
        child = children[0] if type(children) is list and len(children) == 1 else None
        source = item.get('source_calendar_id')
        event = item.get('source_event_id') or item.get('source_identity')
        uid = item.get('source_uid')
        occurrence = item.get('occurrence_id') or ''
    else:
        child = item.get('child_id')
        source = item.get('source_calendar_id')
        event = item.get('source_event_id')
        uid = item.get('source_uid')
        occurrence = ''
    start, end = item.get('start'), item.get('end')
    if not all(type(value) is str and 0 < len(value) <= 500 for value in
               (child, source, event, uid, start, end)):
        raise ReviewRequired('IDENTITY_UNVERIFIED')
    if type(occurrence) is not str or len(occurrence) > 500:
        raise ReviewRequired('IDENTITY_UNVERIFIED')
    identity = [child, source, event, uid, occurrence]
    key = _digest(identity)
    stamp = _digest([identity, start, end])
    return {'key': key, 'stamp': stamp, 'category': category, 'child': child,
            'source': source, 'event': event, 'uid': uid, 'occurrence': occurrence,
            'start': start, 'end': end, 'title': str(item.get('original_title') or ''),
            'reason': str(item.get('reason') or '')}


def load_preview(root: Path) -> dict[str, dict]:
    root = _private_dir(root)
    result = _private_json(root / 'result.json')
    if (result.get('status') != 'PASS' or result.get('external_writes') != 0 or
            type(result.get('source_reads')) is not dict or not result['source_reads'] or
            any(status != 'complete' for status in result['source_reads'].values())):
        raise ReviewRequired('PREVIEW_INCOMPLETE')
    details = _private_json(root / 'private-review.json')
    rows = {}
    conflicts = set()
    for category, name in (('personal', 'activities'), ('team', 'team_activities')):
        items = details.get(name, [])
        if type(items) is not list:
            raise ReviewRequired('PREVIEW_INVALID')
        for item in items:
            if type(item) is not dict:
                raise ReviewRequired('PREVIEW_INVALID')
            try:
                row = _row(category, item)
            except ReviewRequired:
                continue  # Unbound or ambiguous rows cannot receive a choice.
            if row['key'] in rows:
                conflicts.add(row['key'])
            rows[row['key']] = row
    for key in conflicts:
        del rows[key]
    return rows


def load_display(root: Path, rows: dict[str, dict]) -> dict:
    """Private display names stay separate from the exact identity keys."""
    value = _private_json(root / 'display.json')
    try:
        if (set(value) != {'timezone', 'children', 'calendars'} or
                type(value['children']) is not dict or
                type(value['calendars']) is not dict):
            raise ValueError
        zone = ZoneInfo(value['timezone'])
        installation = root / 'config' / 'installation.json'
        if installation.exists() or installation.is_symlink():
            if _private_json(installation).get('timezone') != value['timezone']:
                raise ValueError
        for row in rows.values():
            for kind, key in (('children', row['child']), ('calendars', row['source'])):
                name = value[kind].get(key)
                if type(name) is not str or not name.strip() or len(name) > 100:
                    raise ValueError
            start = datetime.fromisoformat(row['start'].replace('Z', '+00:00'))
            end = datetime.fromisoformat(row['end'].replace('Z', '+00:00'))
            if start.tzinfo is None or end.tzinfo is None or end <= start:
                raise ValueError
        return {'zone': zone, 'children': value['children'],
                'calendars': value['calendars']}
    except (KeyError, TypeError, ValueError):
        raise ReviewRequired('DISPLAY_CONFIG_INVALID') from None


def readable_time(row: dict, zone: ZoneInfo) -> str:
    start = datetime.fromisoformat(row['start'].replace('Z', '+00:00')).astimezone(zone)
    end = datetime.fromisoformat(row['end'].replace('Z', '+00:00')).astimezone(zone)

    def day(value: datetime) -> str:
        year = f' {value.year}' if start.year != end.year else ''
        return f'{value:%A} {value.day} {value:%b}{year}'

    if start.date() == end.date():
        return f'{day(start)} · {start:%H:%M}–{end:%H:%M}'
    return f'{day(start)} · {start:%H:%M}–{day(end)} · {end:%H:%M}'


class DecisionStore:
    def __init__(self, root: Path):
        self.root = _private_dir(root)
        if self.root.resolve().is_relative_to(PROJECT):
            raise ReviewRequired('STATE_OUTSIDE_REPO_REQUIRED')
        self.path = self.root / 'family-decisions.json'

    def load(self) -> dict:
        if not self.path.exists() and not self.path.is_symlink():
            return {}
        value = _private_json(self.path)
        if value.get('schema') != 1 or type(value.get('decisions')) is not dict:
            raise ReviewRequired('DECISIONS_INVALID')
        if any(type(key) is not str or type(entry) is not dict
               for key, entry in value['decisions'].items()):
            raise ReviewRequired('DECISIONS_INVALID')
        return value['decisions']

    def save(self, row: dict, choice: str, rows: dict[str, dict]) -> None:
        if choice not in CHOICES or rows.get(row['key']) != row:
            raise ReviewRequired('CURRENT_ACTIVITY_REQUIRED')
        entries = self.load()
        entries[row['key']] = {'stamp': row['stamp'], 'choice': choice,
                               'needs_review': False,
                               'child': row['child'], 'source': row['source'],
                               'event': row['event'], 'uid': row['uid'],
                               'occurrence': row['occurrence'],
                               'start': row['start'], 'end': row['end'],
                               'title': row['title'], 'category': row['category']}
        self._write(entries)

    def reconcile(self, rows: dict[str, dict]) -> dict:
        """Latch drift, including disappearance, until a fresh parent choice."""
        entries = self.load()
        changed = False
        for key, saved in entries.items():
            if (key not in rows or rows[key]['stamp'] != saved.get('stamp')) and not saved.get('needs_review'):
                saved['needs_review'] = True
                changed = True
        if changed:
            self._write(entries)
        return entries

    def _write(self, entries: dict) -> None:
        payload = json.dumps({'schema': 1, 'decisions': entries},
                             ensure_ascii=False, sort_keys=True, indent=2).encode() + b'\n'
        fd, name = tempfile.mkstemp(prefix='.family-decisions-', dir=self.root)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            if self.path.is_symlink():
                raise ReviewRequired('DECISIONS_INVALID')
            os.replace(name, self.path)
            directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if os.path.exists(name):
                os.unlink(name)


def status(row: dict, entries: dict) -> str:
    saved = entries.get(row['key'])
    if not saved:
        return 'No family decision'
    if saved.get('needs_review') or saved.get('stamp') != row['stamp']:
        return 'Review again: occurrence or time changed'
    return saved.get('choice') if saved.get('choice') in CHOICES else 'Review again'


class DecisionApp:
    def __init__(self, preview: Path, state: Path):
        self.preview = _private_dir(preview)
        self.store = DecisionStore(state)
        self.token = secrets.token_urlsafe(32)

    def __call__(self, environ, start_response):
        method = environ.get('REQUEST_METHOD')
        host = environ.get('HTTP_HOST', '')
        if host.split(':')[0] not in ('127.0.0.1', 'localhost'):
            return self._reply(start_response, HTTPStatus.FORBIDDEN, 'Invalid host')
        if method not in ('GET', 'POST') or environ.get('PATH_INFO') != '/':
            return self._reply(start_response, HTTPStatus.NOT_FOUND, 'Not found')
        try:
            rows = load_preview(self.preview)
            display = load_display(self.preview, rows)
            saved_choice = None
            if method == 'POST':
                origin = environ.get('HTTP_ORIGIN')
                if origin and origin != 'http://' + host:
                    raise ReviewRequired('ORIGIN_INVALID')
                length = int(environ.get('CONTENT_LENGTH') or '0')
                if length < 1 or length > 4096:
                    raise ReviewRequired('FORM_INVALID')
                form = parse_qs(environ['wsgi.input'].read(length).decode('utf-8'),
                                strict_parsing=True)
                if (set(form) != {'token', 'key', 'stamp', 'choice'} or
                        any(len(values) != 1 for values in form.values()) or
                        not secrets.compare_digest(form['token'][0], self.token)):
                    raise ReviewRequired('FORM_INVALID')
                row = rows.get(form['key'][0])
                if row is None or row['stamp'] != form['stamp'][0]:
                    raise ReviewRequired('CURRENT_ACTIVITY_REQUIRED')
                self.store.save(row, form['choice'][0], rows)
            entries = self.store.reconcile(rows)
            if method == 'POST':
                saved_choice = form['choice'][0]
                if status(row, entries) != saved_choice:
                    raise ReviewRequired('SAVE_READBACK_FAILED')
            return self._reply(start_response, HTTPStatus.OK,
                               self._render(rows, entries, display, saved_choice), html=True)
        except (ReviewRequired, ValueError, OSError, UnicodeError, json.JSONDecodeError):
            heading = 'Could not save' if method == 'POST' else 'Could not load planning view'
            return self._reply(start_response, HTTPStatus.CONFLICT,
                               '<!doctype html><html><meta charset="utf-8"><title>Planning error</title>'
                               '<body><h1>' + heading + '</h1><p>No new family decision was confirmed. '
                               'Check the private preview and state, then reload the page.</p>'
                               '<a href="/">Reload</a></body></html>', html=True)

    def _render(self, rows: dict, entries: dict, display: dict,
                saved_choice: str | None = None) -> str:
        parts = ['<!doctype html><html><head><meta charset="utf-8">',
                 '<meta name="viewport" content="width=device-width, initial-scale=1">',
                 '<title>Family planning</title><style>body{font:16px system-ui;max-width:850px;',
                 'margin:2rem auto;padding:0 1rem}article{border:1px solid #ccc;padding:1rem;',
                 'margin:1rem 0}button{margin:.25rem;padding:.65rem;cursor:pointer}'
                 'button[aria-pressed="true"]{background:#d8eeda;border:2px solid #176a38}'
                 '.saved{padding:.8rem;background:#d8eeda}</style></head><body>',
                 '<h1>Family planning</h1><p>Private family choice only. No official RSVP or Google Calendar change.</p>']
        if saved_choice:
            parts.append('<p class="saved" role="status">Saved family decision: ' +
                         escape(saved_choice) + '</p>')
        for category, label in (('personal', 'Personally verified activities'),
                                ('team', 'Team activities – not yet confirmed')):
            parts.append('<h2>' + label + '</h2>')
            for row in rows.values():
                if row['category'] != category:
                    continue
                current = status(row, entries)
                parts.append('<article><strong>' + escape(row['title']) + '</strong><p>Child: ' +
                             escape(display['children'][row['child']]) + ' · Calendar source: ' +
                             escape(display['calendars'][row['source']]) +
                             '<br>Time: ' + escape(readable_time(row, display['zone'])) +
                             '</p><p>Family decision: ' + escape(current) + '</p>')
                parts.append('<form method="post"><input type="hidden" name="token" value="' +
                             self.token + '"><input type="hidden" name="key" value="' +
                             row['key'] + '"><input type="hidden" name="stamp" value="' +
                             row['stamp'] + '">')
                for choice in CHOICES:
                    selected = 'true' if current == choice else 'false'
                    parts.append('<button type="submit" name="choice" value="' + choice +
                                 '" aria-pressed="' + selected + '">' + choice + '</button>')
                parts.append('</form></article>')
        stale = [item for key, item in entries.items() if key not in rows]
        if stale:
            parts.append('<h2>Needs new review</h2>')
            for item in stale:
                parts.append('<p>' + escape(str(item.get('title', 'Activity'))) +
                             ': source occurrence disappeared or identity changed.</p>')
        parts.append('</body></html>')
        return ''.join(parts)

    @staticmethod
    def _reply(start_response, code, body, *, html=False):
        data = body.encode('utf-8')
        start_response(f'{code.value} {code.phrase}', [
            ('Content-Type', ('text/html' if html else 'text/plain') + '; charset=utf-8'),
            ('Content-Length', str(len(data))), ('Cache-Control', 'no-store'),
            ('Referrer-Policy', 'no-referrer'), ('X-Content-Type-Options', 'nosniff')])
        return [data]


def main() -> None:
    parser = argparse.ArgumentParser(description='Local, private Family planning decisions')
    parser.add_argument('--preview', required=True, type=Path)
    parser.add_argument('--state', required=True, type=Path)
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    app = DecisionApp(args.preview, args.state)
    load_display(app.preview, load_preview(app.preview))
    with make_server('127.0.0.1', args.port, app) as server:
        print(f'Family planning: http://127.0.0.1:{server.server_port}/', flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
