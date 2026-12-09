"""One synthetic two-provider daily chain; every external transport is fake."""
import base64
import json
import os
import socket
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from demo_server import DemoApplication
from family_calendar import load_config as load_family
from family_digest_delivery import DeliveryHold, load_config as load_delivery
from family_official_rsvp import collect_invitations, mobile_form, run_day, run_from_sources
from family_rsvp import Hold, Journal
from google_readonly import load_config as load_google
from v01_integration import GuardedProvider, load_installation, send_digest_once


ROOT = Path(__file__).resolve().parents[1]
ZONE = ZoneInfo('Europe/Stockholm')
NOW = datetime(2030, 11, 20, 9, tzinfo=ZONE)
TOKEN = 'synthetic-official-form-token-123456789'


class Request:
    def __init__(self, value): self.value = value
    def execute(self, *, num_retries):
        assert num_retries == 0
        return self.value


class Writer:
    def __init__(self): self.messages_by_id = {}; self.calls = 0
    def users(self): return self
    def messages(self): return self
    def send(self, *, userId, body):
        assert userId == 'me'
        self.calls += 1
        ident = 'synthetic-sent-' + str(self.calls)
        raw = base64.urlsafe_b64decode(body['raw'])
        self.messages_by_id[ident] = BytesParser(policy=policy.default).parsebytes(raw)
        return Request({'id': ident, 'threadId': 'thread-' + ident})


class Reader:
    def __init__(self, writer, *, bad_id=None): self.writer, self.bad_id = writer, bad_id
    def users(self): return self
    def messages(self): return self
    def get(self, *, userId, id, format):
        assert (userId, format) == ('me', 'full')
        message = self.writer.messages_by_id[id]
        headers = [{'name': key, 'value': value} for key, value in message.items()]
        parts = [{'mimeType': part.get_content_type(), 'body': {'data':
                  base64.urlsafe_b64encode(part.get_content().encode('utf-8')).decode()}}
                 for part in message.walk() if part.get_content_type() in ('text/plain', 'text/html')]
        return Request({'id': id, 'threadId': 'thread-' + id,
                        'labelIds': [] if id == self.bad_id else ['SENT'],
                        'internalDate': str(int(NOW.timestamp() * 1000)),
                        'payload': {'headers': headers, 'parts': parts}})


class OfficialFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.conf, self.preview, self.state, self.digest_journal, self.rsvp_journal = (
            root / name for name in ('config', 'preview', 'state', 'digest-journal', 'rsvp-journal'))
        for path in (self.conf, self.preview, self.state, self.digest_journal, self.rsvp_journal):
            path.mkdir(mode=0o700)
        for name in ('demo', 'svenskalag', 'sportadmin', 'family', 'installation',
                     'google-readonly', 'private-access'):
            path = self.conf / (name + '.json')
            path.write_bytes((ROOT / 'config/examples' / (name + '.example.json')).read_bytes())
            path.chmod(0o600)
        self.app = DemoApplication(self.conf, self.rsvp_journal, clock=lambda: NOW)
        base = load_installation(self.conf / 'installation.json')
        self.installation = replace(base, mode='active', sender='digest@synthetic.test',
            recipient='owner@synthetic.test', form_base='https://family.synthetic.test',
            writes={'gmail_send': True, 'provider_save': True, 'calendar_write': False})
        self.delivery_file = self.conf / 'delivery.json'
        self.delivery = {'schema': 1, 'enabled': True,
            'daily_digest': {'recipients': ['owner@synthetic.test', 'other@synthetic.test'],
                             'max_preview_age_hours': 26},
            'rsvp': {'recipients': ['owner@synthetic.test']},
            'gmail': {'sender': 'digest@synthetic.test',
                      'send_token': '/private/send.json',
                      'sent_reader_token': '/private/read.json'}}
        self.delivery_file.write_text(json.dumps(self.delivery)); self.delivery_file.chmod(0o600)
        self.config = load_delivery(self.delivery_file)
        self._write_preview(NOW)
        self.writer = Writer(); self.reader = Reader(self.writer)
        self.providers = lambda inv: GuardedProvider(self.app.providers[inv.question_id],
                                                     self.installation)
        self.provider_configs = {'Svenskalag': self.app.svenskalag,
                                 'SportAdmin': self.app.sportadmin}

    def _write_preview(self, at):
        def write(name, value):
            path = self.preview / name
            path.write_text(json.dumps(value), encoding='utf-8'); path.chmod(0o600)
            return path
        result = write('result.json', {'status': 'PASS', 'external_writes': 0,
                        'source_reads': {'family': 'complete', 'target': 'complete'}})
        os.utime(result, (at.timestamp(), at.timestamp()))
        write('display.json', {'timezone': 'Europe/Stockholm',
              'children': {'child-a': 'Barn A'}, 'calendars': {'source-a': 'Synthetic'}})
        write('private-review.json', {'activities': [], 'team_activities': [
            {'child_id': 'child-a', 'source_calendar_id': 'source-a',
             'source_event_id': 'event-a', 'source_uid': 'uid-a',
             'original_title': 'Träning', 'start': '2030-11-21T17:00:00+01:00',
             'end': '2030-11-21T18:00:00+01:00'}]})

    def _gmail_rows(self):
        sv, sp = self.app.invitations
        team_sv = self.app.svenskalag.teams[0]
        team_sp = self.app.sportadmin.teams[0]
        days = ('mån', 'tis', 'ons', 'tor', 'fre', 'lör', 'sön')
        start_day = f'{days[sv.starts_at.weekday()]} {sv.starts_at.day} nov'
        due_day = f'{days[sv.deadline.weekday()]} {sv.deadline.day} nov'
        html_sv = (f"<p>{sv.child_name} är kallad till: {sv.activity}, {start_day} "
                   f"kl. {sv.starts_at:%H:%M} (Samling: 16:30) Plats: {sv.location} "
                   f"Svara senast {due_day} kl. {sv.deadline:%H:%M}. Kan du närvara? "
                   f"Svara på: <a href='{sv.personal_url}'>Svara</a> "
                   "Denna kallelse är skickad via Svenskalag.se.</p>")
        html_sp = (f"<p>Plats: {sp.location} Svara senast: "
                   f"{sp.deadline:%Y-%m-%d %H:%M} "
                   f"<a href='{sp.personal_url}'>Svara</a></p>")
        stamp = str(int(datetime(2030, 11, 19, 10, tzinfo=ZONE).timestamp() * 1000))
        return ({'provider': 'Svenskalag', 'message_id': 'invite-sv',
                 'sender': team_sv.sender,
                 'subject': f'Kallelse till {sv.activity}, {start_day}.',
                 'html': html_sv, 'internal_date': stamp},
                {'provider': 'SportAdmin', 'message_id': 'invite-sp',
                 'sender': team_sp.sender,
                 'subject': f'Kallelse {sp.activity} {sp.starts_at:%Y-%m-%d %H:%M} '
                            f'för {team_sp.member_name}',
                 'html': html_sp, 'internal_date': stamp})

    def test_intake_digest_owner_request_later_yes_no_readback_and_duplicates(self):
        with patch('v01_integration.read_gmail', return_value=self._gmail_rows()), \
             patch('v01_integration.read_calendars', return_value=()) as calendar, \
             patch.object(socket, 'socket', side_effect=AssertionError('NETWORK_BLOCKED')):
            invitations = self.app.invitations
            result = run_from_sources(self.installation, self.config, None, None,
                load_google(self.conf / 'google-readonly.json'),
                load_family(self.conf / 'family.json'),
                self.app.svenskalag, self.app.sportadmin,
                lambda mid, provider, sender, inv: True,
                self.providers, self.writer, self.reader,
                preview=self.preview, state=self.state,
                digest_journal=self.digest_journal, rsvp_journal=self.rsvp_journal,
                now=NOW, authorized=True, form_token=TOKEN)
            self.assertEqual(calendar.call_count, 1)
            self.assertEqual({row['question_id'] for row in result['official_statuses']},
                             {inv.question_id for inv in invitations})
            self.assertEqual(self.writer.calls, 2)
            self.assertEqual(result['digest']['phase'], 'SENT')
            digest_mail = self.writer.messages_by_id['synthetic-sent-1']
            osa_mail = self.writer.messages_by_id['synthetic-sent-2']
            self.assertEqual((digest_mail['To'], digest_mail['Cc']),
                             ('owner@synthetic.test', 'other@synthetic.test'))
            self.assertEqual((osa_mail['To'], osa_mail['Cc']),
                             ('owner@synthetic.test', None))
            digest_text = digest_mail.get_body(preferencelist=('plain',)).get_content()
            self.assertIn('Official RSVP — verified provider status', digest_text)
            self.assertIn('Svenskalag', digest_text)
            self.assertIn('SportAdmin', digest_text)
            self.assertNotIn('/form/' + TOKEN, digest_text)
            self.assertIn('/form/' + TOKEN,
                          osa_mail.get_body(preferencelist=('html',)).get_content())
            self.assertEqual(len(list(self.digest_journal.glob('digest-*.json'))), 1)
            self.assertEqual(len(list(self.rsvp_journal.glob('digest-*.json'))), 4)
            with self.assertRaisesRegex(Hold, 'DIGEST_QUESTION_ALREADY_REQUESTED'):
                send_digest_once(self.installation, invitations,
                    ('Svenskalag', 'SportAdmin'), self.writer, self.reader,
                    self.rsvp_journal, now=NOW + timedelta(days=1),
                    token=TOKEN + 'next', provider_configs=self.provider_configs,
                    provider_for=self.providers)
            self.assertEqual(self.writer.calls, 2)
            form = mobile_form(self.installation, self.rsvp_journal, NOW.date().isoformat(),
                sent_reader=self.reader, svenskalag_config=self.app.svenskalag,
                sportadmin_config=self.app.sportadmin, provider_for=self.providers,
                clock=lambda: NOW, owner_login='owner@synthetic.test')
            code, page = form.page()
            self.assertEqual(code, 200)
            self.assertIn('YES', page)
            code, rows, _ = form.submit({'d_row-1': ['L'], 'd_row-2': ['L']})
            self.assertEqual([r.outcome for r in rows], ['LATER', 'LATER'])
            self.assertEqual([p.saves for p in self.app.providers.values()], [0, 0])
            code, rows, _ = form.submit({'d_row-1': ['Y'], 'd_row-2': ['N'],
                                         'c_row-2': ['Synthetic reason']})
            self.assertEqual([r.outcome for r in rows], ['CONFIRMED', 'CONFIRMED'])
            code, rows, _ = form.submit({'d_row-1': ['Y'], 'd_row-2': ['N'],
                                         'c_row-2': ['Synthetic reason']})
            self.assertEqual([r.outcome for r in rows], ['ALREADY_CONFIRMED',
                                                           'ALREADY_CONFIRMED'])
            self.assertEqual([p.saves for p in self.app.providers.values()], [1, 1])
            with self.assertRaisesRegex(DeliveryHold, 'DIGEST_DAY_ALREADY_ATTEMPTED'):
                run_day(self.installation, self.config, invitations,
                    self.provider_configs, self.providers, self.writer, self.reader,
                    preview=self.preview, state=self.state,
                    digest_journal=self.digest_journal, rsvp_journal=self.rsvp_journal,
                    now=NOW, authorized=True, form_token=TOKEN)
            self.assertEqual(self.writer.calls, 2)
            next_day = NOW + timedelta(days=1)
            self._write_preview(next_day)
            later = run_day(self.installation, self.config, invitations,
                self.provider_configs, self.providers, self.writer, self.reader,
                preview=self.preview, state=self.state,
                digest_journal=self.digest_journal, rsvp_journal=self.rsvp_journal,
                now=next_day, authorized=True)
            self.assertEqual(self.writer.calls, 3)  # Only the next shared Digest.
            self.assertEqual({row['status'] for row in later['official_statuses']},
                             {'YES', 'NO'})
            self.assertIsNone(later['osa_request'])

    def test_uncertain_osa_sent_holds_both_journals_without_retry(self):
        with patch('v01_integration.read_gmail', side_effect=AssertionError('GMAIL_CALLED')):
            with self.assertRaisesRegex(Hold, 'OFFICIAL_RSVP_DISABLED'):
                run_from_sources(self.installation, self.config, None, None,
                    None, None, self.app.svenskalag, self.app.sportadmin,
                    None, self.providers, self.writer, self.reader,
                    preview=self.preview, state=self.state,
                    digest_journal=self.digest_journal, rsvp_journal=self.rsvp_journal,
                    now=NOW, authorized=False)
            with self.assertRaisesRegex(Hold, 'GMAIL_SENDER_AUTHENTICATION_REQUIRED'):
                collect_invitations(None, None, None, None, self.app.svenskalag,
                                    self.app.sportadmin, now=NOW,
                                    authenticated_message=None)
        self.reader.bad_id = 'synthetic-sent-2'
        with patch.object(socket, 'socket', side_effect=AssertionError('NETWORK_BLOCKED')):
            with self.assertRaisesRegex(Hold, 'DIGEST_SEND_UNCERTAIN_NO_RETRY'):
                run_day(self.installation, self.config, self.app.invitations,
                    self.provider_configs, self.providers, self.writer, self.reader,
                    preview=self.preview, state=self.state,
                    digest_journal=self.digest_journal, rsvp_journal=self.rsvp_journal,
                    now=NOW, authorized=True, form_token=TOKEN)
        self.assertEqual(self.writer.calls, 2)
        self.assertEqual(json.loads(next(self.digest_journal.glob('digest-*.json')).read_text())['phase'],
                         'SENT')
        self.assertEqual(json.loads((self.rsvp_journal / 'digest-2030-11-20.json').read_text())['phase'],
                         'DISPATCH_RESERVED')
        for inv in self.app.invitations:
            self.assertEqual(Journal(self.rsvp_journal).read(inv)['phase'], 'REQUEST_RESERVED')
        with self.assertRaisesRegex(Hold, 'DIGEST_NO_RETRY'):
            send_digest_once(self.installation, self.app.invitations,
                ('Svenskalag', 'SportAdmin'), self.writer, self.reader,
                self.rsvp_journal, now=NOW, token=TOKEN,
                provider_configs=self.provider_configs, provider_for=self.providers)
        self.assertEqual(self.writer.calls, 2)

    def test_next_day_pending_does_not_repeat_owner_request(self):
        with patch.object(socket, 'socket', side_effect=AssertionError('NETWORK_BLOCKED')):
            run_day(self.installation, self.config, self.app.invitations,
                self.provider_configs, self.providers, self.writer, self.reader,
                preview=self.preview, state=self.state,
                digest_journal=self.digest_journal, rsvp_journal=self.rsvp_journal,
                now=NOW, authorized=True, form_token=TOKEN)
            next_day = NOW + timedelta(days=1)
            self._write_preview(next_day)
            result = run_day(self.installation, self.config, self.app.invitations,
                self.provider_configs, self.providers, self.writer, self.reader,
                preview=self.preview, state=self.state,
                digest_journal=self.digest_journal, rsvp_journal=self.rsvp_journal,
                now=next_day, authorized=True)
        self.assertEqual(self.writer.calls, 3)
        self.assertIsNone(result['osa_request'])
        self.assertEqual({row['status'] for row in result['official_statuses']}, {'PENDING'})

    def test_uncertain_provider_readback_warns_owner_once(self):
        with patch.object(socket, 'socket', side_effect=AssertionError('NETWORK_BLOCKED')):
            run_day(self.installation, self.config, self.app.invitations,
                self.provider_configs, self.providers, self.writer, self.reader,
                preview=self.preview, state=self.state,
                digest_journal=self.digest_journal, rsvp_journal=self.rsvp_journal,
                now=NOW, authorized=True, form_token=TOKEN)
            target = self.app.providers[self.app.invitations[0].question_id]
            target.readback = lambda invitation: (_ for _ in ()).throw(
                TimeoutError('synthetic readback timeout'))
            form = mobile_form(self.installation, self.rsvp_journal, NOW.date().isoformat(),
                sent_reader=self.reader, svenskalag_config=self.app.svenskalag,
                sportadmin_config=self.app.sportadmin, provider_for=self.providers,
                clock=lambda: NOW, owner_login='owner@synthetic.test',
                warning_gmail=self.writer)
            fields = {'d_row-1': ['Y'], 'd_row-2': ['L']}
            code, rows, page = form.submit(fields)
            self.assertEqual([row.outcome for row in rows], ['HOLD_NO_RETRY', 'LATER'])
            self.assertIn('Warning status: SENT', page)
            self.assertEqual(self.writer.calls, 3)
            warning = self.writer.messages_by_id['synthetic-sent-3']
            self.assertEqual((warning['To'], warning['Cc']), ('owner@synthetic.test', None))
            self.assertEqual(Journal(self.rsvp_journal).read(self.app.invitations[0])['phase'],
                             'UNCERTAIN')
            code, rows, page = form.submit(fields)
            self.assertEqual(rows[0].outcome, 'HOLD_NO_RETRY')
            self.assertIn('Warning status: ALREADY_ATTEMPTED', page)
            self.assertEqual(self.writer.calls, 3)
