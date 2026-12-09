"""One synthetic Digest chain with blocked external transport."""
import base64
import json
import os
import socket
import tempfile
import unittest
from datetime import datetime
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from family_digest_delivery import DeliveryHold, load_config, send_once


NOW = datetime(2026, 12, 9, 7, tzinfo=ZoneInfo('Europe/Stockholm'))


class FakeGmail:
    def __init__(self, *, uncertain=False, mismatch=False):
        self.calls = 0
        self.raw = None
        self.uncertain = uncertain
        self.mismatch = mismatch

    def users(self):
        return self

    def messages(self):
        return self

    def send(self, *, userId, body):
        assert userId == 'me'
        self.raw = base64.urlsafe_b64decode(body['raw'])
        self.calls += 1
        return self

    def get(self, *, userId, id, format):
        assert (userId, id, format) == ('me', 'synthetic-id', 'full')
        return self

    def execute(self, *, num_retries):
        assert num_retries == 0
        if self.raw is not None:
            if self.uncertain:
                raise OSError('blocked fake send')
            return {'id': 'synthetic-id', 'threadId': 'synthetic-thread'}
        if self.uncertain:
            raise OSError('blocked fake readback')
        message = BytesParser(policy=policy.default).parsebytes(FakeGmail.last_raw)
        headers = [{'name': key, 'value': value} for key, value in message.items()]
        if self.mismatch:
            headers = [dict(header, value='wrong@example.invalid') if header['name'] == 'Cc'
                       else header for header in headers]
        return {'id': 'synthetic-id', 'threadId': 'synthetic-thread',
                'labelIds': ['SENT'], 'payload': {'headers': headers}}


class DigestDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.preview, self.state, self.journal = (root / name for name in ('preview', 'state', 'journal'))
        for path in (self.preview, self.state, self.journal):
            path.mkdir(mode=0o700)
        self.write(self.preview / 'result.json', {'status': 'PASS', 'external_writes': 0,
                   'source_reads': {'family': 'complete', 'target': 'complete'}})
        os.utime(self.preview / 'result.json', (NOW.timestamp(), NOW.timestamp()))
        self.write(self.preview / 'display.json', {'timezone': 'Europe/Stockholm',
                   'children': {'child-a': 'Éva'}, 'calendars': {'source-a': 'Klubb'}})
        self.write(self.preview / 'private-review.json', {'activities': [],
                   'team_activities': [{'child_id': 'child-a', 'source_calendar_id': 'source-a',
                    'source_event_id': 'event-a', 'source_uid': 'uid-a',
                    'original_title': 'Träning', 'start': '2026-12-10T17:00:00+01:00',
                    'end': '2026-12-10T18:00:00+01:00'}]})
        self.config_path = root / 'delivery.json'
        self.data = {'schema': 1, 'enabled': True,
            'daily_digest': {'recipients': ['one@example.invalid', 'two@example.invalid'],
                             'max_preview_age_hours': 26},
            'rsvp': {'recipients': ['one@example.invalid']},
            'gmail': {'sender': 'sender@example.invalid', 'send_token': '/private/send.json',
                      'sent_reader_token': '/private/read.json'}}
        self.write(self.config_path, self.data)

    @staticmethod
    def write(path, value):
        path.write_text(json.dumps(value), encoding='utf-8')
        path.chmod(0o600)

    def run_once(self, writer, reader):
        config = load_config(self.config_path)
        # All underlying socket access is forbidden, including a future warning transport.
        with patch.object(socket, 'socket', side_effect=AssertionError('NETWORK_BLOCKED')):
            return send_once(writer, reader, config=config, preview=self.preview,
                             state=self.state, journal=self.journal, now=NOW, authorized=True)

    def test_one_mime_two_digest_recipients_one_rsvp_owner_and_day_reservation(self):
        writer, reader = FakeGmail(), FakeGmail()
        original_send = writer.send
        def capture(**kwargs):
            result = original_send(**kwargs)
            FakeGmail.last_raw = writer.raw
            return result
        writer.send = capture
        record = self.run_once(writer, reader)
        self.assertEqual((record['phase'], writer.calls), ('SENT', 1))
        self.assertEqual(record['recipients'], ['one@example.invalid', 'two@example.invalid'])
        self.assertEqual(record['rsvp_recipients'], ['one@example.invalid'])
        self.assertEqual(record['official_rsvp'], 'UNAVAILABLE')
        message = BytesParser(policy=policy.default).parsebytes(writer.raw)
        self.assertEqual((message['To'], message['Cc']), ('one@example.invalid', 'two@example.invalid'))
        text = message.get_body(preferencelist=('plain',)).get_content()
        html = message.get_body(preferencelist=('html',)).get_content()
        self.assertIn('Éva', text)
        self.assertIn('Träning', html)
        self.assertIn('Official RSVP: not shown', text)
        self.assertIn('This Digest does not request another reply.', html)
        files = list(self.journal.glob('digest-*.json'))
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
        with self.assertRaisesRegex(DeliveryHold, 'DIGEST_DAY_ALREADY_ATTEMPTED'):
            self.run_once(writer, reader)
        self.assertEqual(writer.calls, 1)

    def test_uncertain_sent_readback_holds_without_retry(self):
        writer, reader = FakeGmail(), FakeGmail(mismatch=True)
        original_send = writer.send
        def capture(**kwargs):
            result = original_send(**kwargs)
            FakeGmail.last_raw = writer.raw
            return result
        writer.send = capture
        with self.assertRaisesRegex(DeliveryHold, 'DIGEST_SEND_UNCERTAIN_NO_RETRY'):
            self.run_once(writer, reader)
        record = json.loads(next(self.journal.glob('digest-*.json')).read_text())
        self.assertEqual((record['phase'], writer.calls), ('DISPATCH_RESERVED', 1))
        with self.assertRaisesRegex(DeliveryHold, 'DIGEST_DAY_ALREADY_ATTEMPTED'):
            self.run_once(writer, reader)
        self.assertEqual(writer.calls, 1)

    def test_pre_gmail_hold_and_separate_rsvp_policy(self):
        self.data['enabled'] = False
        self.write(self.config_path, self.data)
        with self.assertRaisesRegex(DeliveryHold, 'DIGEST_EXPLICIT_AUTHORIZATION_REQUIRED'):
            self.run_once(FakeGmail(), FakeGmail())
        self.data['enabled'] = True
        self.data['rsvp']['recipients'] = ['two@example.invalid', 'one@example.invalid']
        self.write(self.config_path, self.data)
        with self.assertRaisesRegex(DeliveryHold, 'DELIVERY_CONFIG_INVALID'):
            load_config(self.config_path)
        self.data['rsvp']['recipients'] = ['one@example.invalid']
        self.write(self.config_path, self.data)
        os.utime(self.preview / 'result.json', (NOW.timestamp() - 27 * 3600,) * 2)
        with self.assertRaisesRegex(DeliveryHold, 'DIGEST_PREVIEW_STALE'):
            self.run_once(FakeGmail(), FakeGmail())
        self.assertEqual(list(self.journal.glob('digest-*.json')), [])
