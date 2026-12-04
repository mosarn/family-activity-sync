import io
import json
import os
from pathlib import Path
import re
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
from urllib.request import urlopen
from wsgiref.simple_server import make_server

from family_decisions import DecisionApp, DecisionStore, load_preview, status


def item(child='child-a', source='calendar-a', event='event-1', start='2026-12-12T13:00:00+01:00'):
    return {'child_id': child, 'source_calendar_id': source,
            'source_event_id': event, 'source_uid': 'ical-1',
            'original_title': 'Training', 'start': start,
            'end': '2026-12-12T14:00:00+01:00'}


class DecisionsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.preview = self.root / 'preview'
        self.state = self.root / 'state'
        self.preview.mkdir(mode=0o700)
        self.state.mkdir(mode=0o700)
        self._write('result.json', {'status': 'PASS', 'external_writes': 0,
                                    'source_reads': {'calendar-a': 'complete'}})
        self._write('display.json', {'timezone': 'Europe/Stockholm',
                                     'children': {'child-a': 'Child One', 'child-b': 'Child Two'},
                                     'calendars': {'calendar-a': 'Swimming calendar',
                                                   'calendar-b': 'Team calendar'}})
        self.set_items([item()])

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, name, value):
        path = self.preview / name
        path.write_text(json.dumps(value), encoding='utf-8')
        os.chmod(path, 0o600)

    def set_items(self, team):
        self._write('private-review.json', {'activities': [],
                                             'team_activities': team,
                                             'uncertain_candidates': []})

    def request(self, app, method='GET', form=None, headers=None):
        payload = urlencode(form or {}).encode()
        answer = {}
        def start(status, headers):
            answer['status'], answer['headers'] = status, dict(headers)
        body = b''.join(app({'REQUEST_METHOD': method, 'PATH_INFO': '/',
                             'HTTP_HOST': '127.0.0.1:8765',
                             'CONTENT_LENGTH': str(len(payload)),
                             'wsgi.input': io.BytesIO(payload), **(headers or {})}, start))
        self.last_headers = answer['headers']
        return answer['status'], body.decode()

    def test_referrer_policy_form_post_and_existing_guards(self):
        app = DecisionApp(self.preview, self.state)
        code, page = self.request(app)
        self.assertEqual(code, '200 OK')
        self.assertEqual(self.last_headers['Referrer-Policy'], 'same-origin')
        self.assertNotIn('http://', page)
        self.assertNotIn('https://', page)
        hidden = dict(re.findall(r'name="(token|key|stamp)" value="([^"]+)"', page))
        form = {**hidden, 'choice': 'Plan to attend'}
        for origin in ('null', 'http://unrelated.example'):
            code, _ = self.request(app, 'POST', form, {'HTTP_ORIGIN': origin})
            self.assertEqual(code, '409 Conflict')
            self.assertEqual(self.last_headers['Referrer-Policy'], 'same-origin')
            self.assertFalse((self.state / 'family-decisions.json').exists())
        code, _ = self.request(app, 'POST', {**form, 'token': 'bad-token'},
                               {'HTTP_ORIGIN': 'http://127.0.0.1:8765'})
        self.assertEqual(code, '409 Conflict')
        self.assertFalse((self.state / 'family-decisions.json').exists())
        for choice in ('Plan to attend', 'Not attending'):
            code, saved = self.request(app, 'POST', {**hidden, 'choice': choice},
                                       {'HTTP_ORIGIN': 'http://127.0.0.1:8765'})
            self.assertEqual(code, '200 OK')
            self.assertIn('Saved family decision: ' + choice, saved)
            self.assertIn('Family decision: ' + choice, self.request(app)[1])
        self.assertEqual(len(DecisionStore(self.state).load()), 1)

    def test_browser_save_change_restart_and_no_external_calls(self):
        app = DecisionApp(self.preview, self.state)
        code, page = self.request(app)
        self.assertEqual(code, '200 OK')
        self.assertIn('Team activities – not yet confirmed', page)
        self.assertIn('Child One', page)
        self.assertIn('Swimming calendar', page)
        self.assertIn('Saturday 12 Dec · 13:00–14:00', page)
        self.assertNotIn('Save family decision</button>', page)
        self.assertNotIn('type="radio"', page)
        self.assertIn('Family decision: No family decision', page)
        hidden = dict(re.findall(r'name="(token|key|stamp)" value="([^"]+)"', page))
        for choice in ('Plan to attend', 'Not attending', 'Decide later'):
            code, page = self.request(app, 'POST', {**hidden, 'choice': choice})
            self.assertEqual(code, '200 OK')
            self.assertIn('Family decision: ' + choice, page)
            self.assertIn('Saved family decision: ' + choice, page)
            self.assertIn('Family decision: ' + choice, self.request(app)[1])
        self.assertNotIn('No family decision', page)
        restarted = DecisionApp(self.preview, self.state)
        self.assertIn('Family decision: Decide later', self.request(restarted)[1])
        self.assertEqual(self.state.joinpath('family-decisions.json').stat().st_mode & 0o777, 0o600)

    def test_child_source_time_ambiguity_and_missing(self):
        self.set_items([item(), item('child-b', 'calendar-a', 'event-2'),
                        item('child-a', 'calendar-b', 'event-1')])
        rows = load_preview(self.preview)
        self.assertEqual(len(rows), 3)
        store = DecisionStore(self.state)
        for row in rows.values():
            store.save(row, 'Plan to attend', rows)
        changed = item(start='2026-12-12T15:00:00+01:00')
        self.set_items([changed, item('child-b', 'calendar-a', 'event-2')])
        current = load_preview(self.preview)
        states = {row['child'] + row['source']: status(row, store.load())
                  for row in current.values()}
        self.assertIn('Review again', states['child-acalendar-a'])
        self.assertEqual(states['child-bcalendar-a'], 'Plan to attend')
        self.assertEqual(len(set(store.load()) - set(current)), 1)
        store.reconcile(current)
        self.set_items([item(), item('child-b', 'calendar-a', 'event-2'),
                        item('child-a', 'calendar-b', 'event-1')])
        returned = load_preview(self.preview)
        self.assertTrue(all(status(row, store.reconcile(returned)).startswith('Review again')
                            for row in returned.values() if row['child'] == 'child-a'))
        self.set_items([changed, changed])
        self.assertEqual(load_preview(self.preview), {})

    def test_incomplete_preview_and_stale_post_hold(self):
        app = DecisionApp(self.preview, self.state)
        page = self.request(app)[1]
        hidden = dict(re.findall(r'name="(token|key|stamp)" value="([^"]+)"', page))
        self.set_items([item(start='2026-12-12T15:00:00+01:00')])
        code, _ = self.request(app, 'POST', {**hidden, 'choice': 'Plan to attend'})
        self.assertEqual(code, '409 Conflict')
        self._write('result.json', {'status': 'HOLD', 'external_writes': 0,
                                    'source_reads': {'calendar-a': 'failed'}})
        self.assertEqual(self.request(app)[0], '409 Conflict')
        self.assertFalse((self.state / 'family-decisions.json').exists())

    def test_personal_category_stays_separate(self):
        personal = {**item(), 'child_ids': ['child-a'],
                    'source_identity': 'calendar-a:event-1', 'action': 'REUSE'}
        self._write('private-review.json', {'activities': [personal],
                                             'team_activities': [item('child-b', 'calendar-a', 'event-2')],
                                             'uncertain_candidates': [item('unknown')]})
        rows = load_preview(self.preview)
        self.assertEqual({row['category'] for row in rows.values()}, {'personal', 'team'})
        page = self.request(DecisionApp(self.preview, self.state))[1]
        self.assertIn('Personally verified activities', page)
        self.assertIn('Team activities – not yet confirmed', page)
        self.assertIn('No official RSVP or Google Calendar change', page)

    def test_timezone_and_overnight(self):
        overnight = {**item(start='2026-12-12T22:30:00+00:00'),
                     'end': '2026-12-13T00:30:00+00:00'}
        self.set_items([overnight])
        page = self.request(DecisionApp(self.preview, self.state))[1]
        self.assertIn('Saturday 12 Dec · 23:30–Sunday 13 Dec · 01:30', page)
        self.assertNotIn('calendar-a', page)
        self.assertNotIn('event-1', page)

    def test_failed_save_is_explicit_and_unconfirmed(self):
        app = DecisionApp(self.preview, self.state)
        page = self.request(app)[1]
        hidden = dict(re.findall(r'name="(token|key|stamp)" value="([^"]+)"', page))
        with patch.object(app.store, '_write', side_effect=OSError('synthetic disk failure')):
            code, failed = self.request(app, 'POST', {**hidden, 'choice': 'Decide later'})
        self.assertEqual(code, '409 Conflict')
        self.assertIn('Could not save', failed)
        self.assertIn('No new family decision was confirmed', failed)
        self.assertNotIn('Saved family decision', failed)
        self.assertIn('Family decision: No family decision', self.request(app)[1])

    def test_choice_writes_only_private_state_without_network(self):
        app = DecisionApp(self.preview, self.state)
        page = self.request(app)[1]
        hidden = dict(re.findall(r'name="(token|key|stamp)" value="([^"]+)"', page))
        with patch.object(socket.socket, 'connect', side_effect=AssertionError('network forbidden')):
            code, saved = self.request(app, 'POST', {**hidden, 'choice': 'Plan to attend'})
        self.assertEqual(code, '200 OK')
        self.assertIn('Saved family decision: Plan to attend', saved)
        self.assertEqual(list(self.state.iterdir()), [self.state / 'family-decisions.json'])

    def test_real_loopback_http_page(self):
        app = DecisionApp(self.preview, self.state)
        with make_server('127.0.0.1', 0, app) as server:
            thread = threading.Thread(target=server.handle_request)
            thread.start()
            try:
                with urlopen(f'http://127.0.0.1:{server.server_port}/', timeout=3) as reply:
                    self.assertEqual(reply.status, 200)
                    self.assertIn(b'type="submit" name="choice"', reply.read())
            finally:
                thread.join(timeout=3)
            self.assertFalse(thread.is_alive())


if __name__ == '__main__':
    unittest.main()
