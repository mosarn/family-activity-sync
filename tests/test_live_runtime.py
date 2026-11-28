"""Injected-client tests for live wiring; no real network or credentials."""
import base64
import hashlib
import io
import json
import shutil
import tempfile
import unittest
from datetime import datetime
from email import message_from_bytes
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from family_calendar import (activity_from_event, calendar_only_activity,
                             load_config as load_family)
from family_rsvp import Hold, Observation
from demo_server import DemoApplication
from google_readonly import load_config as load_google
from live_runtime import LiveMobile, Services, run_live_tick, verified_collection
from private_access import OwnerGate
from v01_integration import load_family_bundle
from sportadmin_adapter import load_config as load_sportadmin
from svenskalag_adapter import load_config as load_svenskalag

ROOT = Path(__file__).resolve().parents[1]


class Request:
    def __init__(self, value): self.value = value; self.headers = {}
    def execute(self, **kwargs):
        assert kwargs == {'num_retries': 0}
        return self.value


class CalendarReader:
    def __init__(self): self.rows = []; self.gets = 0
    def events(self): return self
    def list(self, **kwargs): return Request({'items': list(self.rows), 'nextPageToken': None})
    def get(self, **kwargs):
        self.gets += 1
        match = [v for v in self.rows if v['id'] == kwargs['eventId']]
        return Request(match[0] if len(match) == 1 else {})


class CalendarWriter:
    def __init__(self, reader): self.reader = reader; self.writes = 0
    def events(self): return self
    def insert(self, **kwargs):
        self.writes += 1
        self.reader.rows.append({'id': kwargs['body']['id'], 'etag': 'synthetic-etag',
                                 'status': 'confirmed', **kwargs['body']})
        return Request({})
    def patch(self, **kwargs): raise AssertionError('no patch expected')


class GmailWriter:
    def __init__(self): self.message = None; self.sends = 0
    def users(self): return self
    def messages(self): return self
    def send(self, **kwargs):
        self.sends += 1
        self.message = message_from_bytes(base64.urlsafe_b64decode(kwargs['body']['raw']))
        return Request({'id':'synthetic-sent-1','threadId':'synthetic-thread-1'})


class SentReader:
    def __init__(self, writer, now): self.writer = writer; self.now = now
    def users(self): return self
    def messages(self): return self
    def get(self, **kwargs):
        assert kwargs['id'] == 'synthetic-sent-1' and kwargs['format'] == 'full'
        message = self.writer.message
        parts = [{'mimeType':part.get_content_type(), 'body':{
            'data':base64.urlsafe_b64encode(part.get_payload(decode=True)).decode()}}
            for part in message.walk() if part.get_content_type() in ('text/plain','text/html')]
        headers = [{'name':name,'value':message[name]}
                   for name in ('From','To','Subject','Message-ID')]
        return Request({'id':'synthetic-sent-1','threadId':'synthetic-thread-1',
            'labelIds':['SENT'], 'internalDate':str(int(self.now.timestamp()*1000)),
            'payload':{'headers':headers,'parts':parts}})


class LiveRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='fas-live-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = self.root / 'config'; self.config.mkdir(mode=0o700)
        self.journal = self.root / 'journal'; self.journal.mkdir(mode=0o700)
        for name in ('installation','google-readonly','svenskalag','sportadmin',
                     'family','private-access','demo'):
            target = self.config / (name + '.json')
            shutil.copyfile(ROOT / 'config/examples' / (name + '.example.json'), target)
            target.chmod(0o600)

    def _config(self, mode='read_only', calendar_write=False,
                gmail_send=False, provider_save=False, provider_inspection=True):
        target = self.config / 'installation.json'
        data = json.loads(target.read_text())
        data['mode'] = mode
        data['provider_inspection'] = provider_inspection
        data['writes']['calendar_write'] = calendar_write
        data['writes']['gmail_send'] = gmail_send
        data['writes']['provider_save'] = provider_save
        if mode == 'active':
            data['digest'] = {'sender':'digest@synthetic.test',
                'recipient':'parent@synthetic.test',
                'form_base':'https://family.synthetic.test'}
            google = self.config / 'google-readonly.json'
            g = json.loads(google.read_text()); g['account'] = data['digest']['sender']
            google.write_text(json.dumps(g)); google.chmod(0o600)
            owner = self.config / 'private-access.json'
            o = json.loads(owner.read_text()); o['owner_login'] = 'owner@synthetic.test'
            o['scrypt_digest_hex'] = hashlib.scrypt(b'private-test-passphrase-2030',
                salt=bytes.fromhex(o['scrypt_salt_hex']), n=16384, r=8, p=1, dklen=32).hex()
            owner.write_text(json.dumps(o)); owner.chmod(0o600)
        target.write_text(json.dumps(data)); target.chmod(0o600)

    def _source(self):
        family = load_family(self.config / 'family.json')
        return activity_from_event(family, family.sources[0].calendar_id, {
            'id':'synthetic-ical-occurrence-1', 'iCalUID':'uid-1@example.invalid',
            'status':'confirmed', 'summary':'Träning i Exempelhallen',
            'start':{'dateTime':'2030-11-23T17:00:00+01:00'},
            'end':{'dateTime':'2030-11-23T18:00:00+01:00'},
            'location':'Exempelhallen'})

    def test_google_only_config_does_not_create_provider_factory(self):
        self._config(provider_inspection=False)
        installation, _, sv, sp, _ = load_family_bundle(self.config)
        from live_runtime import load_private_services
        calendar = CalendarReader()
        with patch('live_runtime.load_services', return_value=(None, calendar)) as reader, \
             patch('live_runtime.provider_for_installation', side_effect=AssertionError('provider factory')), \
             patch('live_runtime.load_writer_services', side_effect=AssertionError('writer loaded')):
            services = load_private_services(self.config, installation, sv, sp)
        reader.assert_called_once_with(
            self.config / installation.credentials['google_reader_token'],
            calendar_only=True)
        self.assertIsNone(services.gmail_reader)
        self.assertIs(services.calendar_reader, calendar)
        self.assertIsNone(services.provider_for)
        self.assertIsNone(services.gmail_sender)
        self.assertIsNone(services.calendar_writer)

    def test_provider_mode_keeps_two_scope_loader_path(self):
        self._config(provider_inspection=True)
        installation, _, sv, sp, _ = load_family_bundle(self.config)
        from live_runtime import load_private_services
        gmail, calendar, provider = object(), CalendarReader(), object()
        with patch('live_runtime.load_services', return_value=(gmail, calendar)) as reader, \
             patch('live_runtime.provider_for_installation', return_value=provider), \
             patch('live_runtime.load_writer_services', side_effect=AssertionError('writer loaded')):
            services = load_private_services(self.config, installation, sv, sp)
        reader.assert_called_once_with(
            self.config / installation.credentials['google_reader_token'],
            calendar_only=False)
        self.assertIs(services.gmail_reader, gmail)
        self.assertIs(services.calendar_reader, calendar)
        self.assertIs(services.provider_for, provider)
        self.assertIsNone(services.gmail_sender)
        self.assertIsNone(services.calendar_writer)

    def test_present_reader_writer_client_alias_still_holds(self):
        self._config(provider_inspection=False)
        now = datetime.fromisoformat('2030-11-20T06:00:00+01:00')
        shared_gmail, shared_calendar = object(), CalendarReader()
        for services in (
                Services(shared_gmail, CalendarReader(), None,
                         gmail_sender=shared_gmail),
                Services(None, shared_calendar, None,
                         calendar_writer=shared_calendar)):
            with self.assertRaisesRegex(Hold, 'LIVE_CLIENT_SEPARATION_REQUIRED'):
                run_live_tick(self.config, self.journal, now, services)

    def test_google_only_minimal_config_ignores_provider_files(self):
        self._config(provider_inspection=False)
        path = self.config / 'installation.json'
        value = json.loads(path.read_text())
        value['digest'] = {'sender': value['digest']['sender']}
        value['components'] = {'google':'google-readonly.json', 'family':'family.json'}
        value['credentials'] = {'google_reader_token':'token.json'}
        path.write_text(json.dumps(value)); path.chmod(0o600)
        google = self.config / 'google-readonly.json'
        g = json.loads(google.read_text()); g['gmail_sources'] = []
        google.write_text(json.dumps(g)); google.chmod(0o600)
        (self.config / 'svenskalag.json').unlink()
        (self.config / 'sportadmin.json').unlink()
        installation, _, sv, sp, _ = load_family_bundle(self.config)
        self.assertIsNone(sv)
        self.assertIsNone(sp)
        from live_runtime import load_private_services
        with patch('live_runtime.load_services', return_value=(object(), CalendarReader())), \
             patch('live_runtime.provider_for_installation', side_effect=AssertionError('provider')):
            services = load_private_services(self.config, installation, sv, sp)
        self.assertIsNone(services.provider_for)
        now = datetime.fromisoformat('2030-11-20T06:00:00+01:00')
        with patch('v01_integration.read_gmail', return_value=()) as gmail_read, \
             patch('v01_integration.read_calendars', return_value=()) as calendar_read:
            result = run_live_tick(self.config, self.journal, now, services)
        self.assertEqual(result, {'collect': {'invitations': 0, 'activities': 0,
                                              'unclassified_holds': 0}})
        gmail_read.assert_not_called()
        calendar_read.assert_called_once()

    def test_google_only_scheduler_reads_google_without_provider(self):
        self._config(provider_inspection=False)
        gmail, calendar = object(), CalendarReader()
        services = Services(gmail, calendar, None)
        for minute, job in (('06:00', 'collect'), ('06:20', 'family'), ('07:00', 'digest')):
            now = datetime.fromisoformat('2030-11-20T' + minute + ':00+01:00')
            with patch('v01_integration.read_gmail', return_value=({'provider':'Svenskalag'},)) as gm, \
                 patch('v01_integration.read_calendars', return_value=()) as cal, \
                 patch('v01_integration.parse_svenskalag', side_effect=AssertionError('provider parser')), \
                 patch('v01_integration.parse_sportadmin', side_effect=AssertionError('provider parser')):
                result = run_live_tick(self.config, self.journal, now, services)
            self.assertIn(job, result)
            gm.assert_not_called()
            cal.assert_called_once()
        self.assertEqual(result['digest'], {'pending':0, 'sent':False})
        self.assertEqual(calendar.gets, 0)
        self.assertEqual(list(self.journal.glob('*.json')), [])

    def _google_only_family_rows(self, rows, *, ambiguous=False):
        self._config(provider_inspection=False)
        family_path = self.config / 'family.json'
        if ambiguous:
            value = json.loads(family_path.read_text())
            value['sources'][0]['match_prefixes'] = value['sources'][0]['training_prefixes']
            family_path.write_text(json.dumps(value)); family_path.chmod(0o600)
        family = load_family(family_path)
        source_id = family.sources[0].calendar_id
        events = tuple({'calendar_id':source_id, 'kind':'ical_subscription',
                        'event_id':event_id, 'ical_uid':uid,
                        'summary':title, 'status':'confirmed',
                        'start':{'dateTime':'2030-11-23T17:00:00+01:00'},
                        'end':{'dateTime':'2030-11-23T18:00:00+01:00'},
                        'location':''} for event_id, uid, title in rows)
        services = Services(None, CalendarReader(), None)
        now = datetime.fromisoformat('2030-11-20T06:20:00+01:00')
        with patch('v01_integration.read_gmail', return_value=()), \
             patch('v01_integration.read_calendars', return_value=events):
            return run_live_tick(self.config, self.journal, now, services)

    def test_google_only_family_classified_only(self):
        result = self._google_only_family_rows((('one','uid-one','Träning syntetisk'),))
        self.assertEqual(result['family'], {'sources':0, 'planned':0,
            'writes':0, 'holds':1, 'unclassified_holds':1})

    def test_google_only_family_mixed_classified_and_unclassified(self):
        result = self._google_only_family_rows((
            ('one','uid-one','Träning syntetisk'),
            ('two','uid-two','Samling syntetisk')))
        self.assertEqual(result['family'], {'sources':0, 'planned':0,
            'writes':0, 'holds':2, 'unclassified_holds':2})
        self.assertEqual(list((self.journal/'family_intents').glob('*.json')), [])
        with self.assertRaisesRegex(Hold, 'SCHEDULE_NO_RETRY'):
            self._google_only_family_rows((
                ('one','uid-one','Träning syntetisk'),
                ('two','uid-two','Samling syntetisk')))

    def test_google_only_family_no_classified_activities(self):
        result = self._google_only_family_rows((('one','uid-one','Samling syntetisk'),))
        self.assertEqual(result['family'], {'sources':0, 'planned':0,
            'writes':0, 'holds':1, 'unclassified_holds':1})

    def test_google_only_family_invalid_identity_and_ambiguous_prefix_hold(self):
        with self.assertRaisesRegex(Hold, 'SCHEDULE_UNCERTAIN_NO_RETRY'):
            self._google_only_family_rows((('one',None,'Samling syntetisk'),))
        self.assertEqual(list((self.journal/'family_intents').glob('*.json')), [])
        # Use a fresh journal so the second case tests classification, not NO_RETRY.
        other = self.root / 'journal-other'; other.mkdir(mode=0o700)
        self.journal = other
        with self.assertRaisesRegex(Hold, 'SCHEDULE_UNCERTAIN_NO_RETRY'):
            self._google_only_family_rows((('two','uid-two','Träning syntetisk'),),
                                          ambiguous=True)

    def test_google_only_family_duplicate_identity_still_holds(self):
        with self.assertRaisesRegex(Hold, 'SCHEDULE_UNCERTAIN_NO_RETRY'):
            self._google_only_family_rows((
                ('one','uid-one','Träning syntetisk'),
                ('one','uid-one','Samling syntetisk')))

    def test_google_only_unconfigured_calendar_identity_holds(self):
        self._config(provider_inspection=False)
        google = load_google(self.config/'google-readonly.json')
        family = load_family(self.config/'family.json')
        from v01_integration import collect_sources
        row = {'calendar_id':'other@example.invalid', 'event_id':'one',
               'ical_uid':'uid-one', 'summary':'Samling syntetisk',
               'status':'confirmed', 'start':{'dateTime':'2030-11-23T17:00:00+01:00'},
               'end':{'dateTime':'2030-11-23T18:00:00+01:00'}, 'location':''}
        with patch('v01_integration.read_gmail', return_value=()), \
             patch('v01_integration.read_calendars', return_value=(row,)):
            with self.assertRaisesRegex(Hold, 'FAMILY_SOURCE_UNCONFIGURED'):
                collect_sources(None, None, google, family, None, None,
                    now=datetime.fromisoformat('2030-11-20T06:20:00+01:00'),
                    authenticated_message=lambda *args: False,
                    provider_inspection=False, unclassified_out=[])

    def test_google_only_mobile_rejected_before_services_or_port(self):
        self._config(provider_inspection=False)
        import os
        import sys
        import live_runtime
        with patch.dict(os.environ, {'FAS_CONFIG_ROOT':str(self.config),
                                     'FAS_JOURNAL_ROOT':str(self.journal)}), \
             patch.object(sys, 'argv', ['live_runtime', 'mobile']), \
             patch('live_runtime.load_private_services', side_effect=AssertionError('services started')):
            with self.assertRaisesRegex(SystemExit, 'GOOGLE_ONLY_MOBILE_DISABLED'):
                live_runtime.main()

    def test_google_only_flag_rejected_in_active_mode(self):
        self._config('active', provider_inspection=False)
        with self.assertRaisesRegex(Hold, 'INSTALLATION_CONFIG_INVALID'):
            load_family_bundle(self.config)

    def test_gmail_candidate_needs_independent_exact_provider_page(self):
        google = load_google(self.config / 'google-readonly.json')
        family = load_family(self.config / 'family.json')
        sv = load_svenskalag(self.config / 'svenskalag.json')
        sp = load_sportadmin(self.config / 'sportadmin.json')
        row = {'provider':'SportAdmin','message_id':'synthetic-message-1',
            'sender':'sport@example.invalid',
            'subject':'Kallelse Exempel SK P14: Träning 2030-11-21 17:00 för Barn C Exempel',
            'html':"<p>Plats: Exempelhallen Svara senast: 2030-11-20 12:00 <a href='https://portal.example.invalid/calling/11111111-1111-4111-8111-111111111111'>Svara</a></p>",
            'internal_date':str(int(datetime.fromisoformat('2030-11-19T10:00:00+01:00').timestamp()*1000))}
        now = datetime.fromisoformat('2030-11-19T11:00:00+01:00')
        class Provider:
            def __init__(self, good): self.good = good
            def inspect(self, inv):
                if not self.good: raise Hold('PERSONAL_MEMBER_UNVERIFIED')
                return Observation('PENDING','synthetic-member',inv.personal_url,True)
        with patch('v01_integration.read_gmail', return_value=(row,)), \
             patch('v01_integration.read_calendars', return_value=()):
            accepted = verified_collection(google,sv,sp,family,
                Services(object(),object(),lambda inv: Provider(True)), now=now)
            self.assertEqual((len(accepted[0]),len(accepted[1])),(1,0))
            with self.assertRaisesRegex(Hold,'PERSONAL_MEMBER_UNVERIFIED'):
                verified_collection(google,sv,sp,family,
                    Services(object(),object(),lambda inv: Provider(False)), now=now)

    def test_read_only_calendar_plan_has_no_write_or_journal(self):
        self._config()
        reader = CalendarReader(); source = self._source()
        services = Services(object(),reader,lambda inv: None)
        now = datetime.fromisoformat('2030-11-20T06:20:00+01:00')
        with patch('live_runtime.verified_collection',return_value=((),(source,))):
            result = run_live_tick(self.config,self.journal,now,services)
        self.assertEqual(result['family']['writes'],0)
        self.assertEqual(result['family']['planned'],0)
        self.assertEqual(result['family']['holds'],1)
        self.assertEqual(reader.gets,0)
        with self.assertRaisesRegex(Hold,'SCHEDULE_NO_RETRY'):
            with patch('live_runtime.verified_collection',return_value=((),(source,))):
                run_live_tick(self.config,self.journal,now,services)

    def test_read_only_shared_calendar_only_plans_without_writes(self):
        self._config()
        path = self.config / 'family.json'
        value = json.loads(path.read_text())
        value['calendar_only_sources'] = [{'id': 'direct-feed', 'type': 'calendar_only',
                                           'children': ['child-a', 'child-c']}]
        path.write_text(json.dumps(value)); path.chmod(0o600)
        family = load_family(path)
        now = datetime.fromisoformat('2030-11-20T06:20:00+01:00')
        source = calendar_only_activity(family, 'direct-feed', uid='one@example.invalid',
            occurrence_id=None, child_ids=('child-a', 'child-c'),
            original_title='Original event', start=now, end=now.replace(hour=7),
            location='Synthetic hall')
        reader = CalendarReader()
        with patch('live_runtime.verified_collection', return_value=((), (source,))):
            result = run_live_tick(self.config, self.journal, now,
                                   Services(object(), reader, lambda inv: None))
        self.assertEqual(result['family']['planned'], 1)
        self.assertEqual(result['family']['writes'], 0)
        self.assertEqual(reader.gets, 0)
        self.assertEqual(list((self.journal/'family_intents').glob('*.json')), [])

    def test_read_only_family_tick_collects_direct_ics_without_writes(self):
        from direct_ical import read_source
        self._config(provider_inspection=False)
        path = self.config / 'family.json'
        value = json.loads(path.read_text())
        value['calendar_only_sources'] = [{'id': 'direct-feed', 'type': 'calendar_only',
            'children': ['child-a', 'child-c'],
            'url': 'https://club.example.invalid/feed.ics'}]
        path.write_text(json.dumps(value)); path.chmod(0o600)
        payload = ('\r\n'.join(('BEGIN:VCALENDAR', 'VERSION:2.0',
            'PRODID:-//Synthetic runtime//EN', 'BEGIN:VEVENT',
            'UID:shared@example.invalid', 'SUMMARY:Shared activity',
            'DTSTART;TZID=Europe/Stockholm:20301123T170000',
            'DTEND;TZID=Europe/Stockholm:20301123T180000',
            'END:VEVENT', 'END:VCALENDAR', ''))).encode()
        calls = []
        def direct(config, source_id, *, now):
            calls.append(source_id)
            return read_source(config, source_id, now=now,
                               fetcher=lambda source: payload)
        reader = CalendarReader()
        now = datetime.fromisoformat('2030-11-20T06:20:00+01:00')
        with patch('v01_integration.read_gmail', return_value=()), \
             patch('v01_integration.read_calendars', return_value=()), \
             patch('v01_integration.read_direct_ical', side_effect=direct):
            result = run_live_tick(self.config, self.journal, now,
                                   Services(object(), reader, None))
        self.assertEqual(calls, ['direct-feed'])
        self.assertEqual(result['family'], {'sources': 1, 'planned': 1,
            'writes': 0, 'holds': 0, 'unclassified_holds': 0})
        self.assertEqual(list((self.journal/'family_intents').glob('*.json')), [])
        self.assertEqual(reader.gets, 0)

    def test_read_only_family_tick_observes_absence_without_calendar_write(self):
        from direct_ical import read_source
        from family_calendar import AbsenceJournal, FamilyJournal, execute_one, plan
        from family_calendar_demo import SyntheticCalendar
        self._config(provider_inspection=False)
        path = self.config / 'family.json'
        value = json.loads(path.read_text())
        value['calendar_only_sources'] = [{'id':'direct-feed', 'type':'calendar_only',
            'children':['child-a', 'child-c'],
            'url':'https://club.example.invalid/feed.ics'}]
        path.write_text(json.dumps(value)); path.chmod(0o600)
        family = load_family(path)
        now = datetime.fromisoformat('2030-11-20T06:20:00+01:00')
        start = datetime.fromisoformat('2030-11-25T17:00:00+01:00')
        source = calendar_only_activity(family, 'direct-feed', uid='gone@example.invalid',
            occurrence_id=None, child_ids=('child-a','child-c'),
            original_title='Shared event', start=start,
            end=datetime.fromisoformat('2030-11-25T18:00:00+01:00'), location='Hall')
        intents = self.journal / 'family_intents'; intents.mkdir(mode=0o700)
        family_journal = FamilyJournal(intents)
        synthetic = SyntheticCalendar(self.journal, family.family_calendar_id)
        action = plan(family, (source,), (), source_complete=True,
                      destination_complete=True)[0]
        execute_one(family, source, action, synthetic, family_journal,
                    source_complete=True, destination_complete=True)
        reader = CalendarReader(); reader.rows = list(synthetic.list_events())
        empty_feed = ('\r\n'.join(('BEGIN:VCALENDAR', 'VERSION:2.0',
            'PRODID:-//Synthetic runtime//EN', 'END:VCALENDAR', ''))).encode()
        def direct(config, source_id, *, now):
            return read_source(config, source_id, now=now,
                               fetcher=lambda _: empty_feed)
        with patch('v01_integration.read_gmail', return_value=()), \
             patch('v01_integration.read_calendars', return_value=()), \
             patch('v01_integration.read_direct_ical', side_effect=direct):
            result = run_live_tick(self.config, self.journal, now,
                                   Services(object(), reader, None))
        self.assertEqual(result['family'], {'sources':1, 'planned':1,
            'writes':0, 'holds':0, 'unclassified_holds':0})
        self.assertEqual(reader.rows[0]['status'], 'confirmed')
        self.assertEqual(AbsenceJournal(self.journal/'family_absence')
                         .state(source.identity)['first_absent_at'], now.isoformat())
        self.assertEqual(synthetic.writes, 1)

    def test_google_only_paged_destination_still_writes_zero(self):
        self._config(provider_inspection=False)
        source = self._source()
        class PagedDestination(CalendarReader):
            def __init__(self):
                super().__init__(); self.calls = []
            def list(self, **kwargs):
                self.calls.append(kwargs)
                if len(self.calls) == 1:
                    return Request({'items': [], 'nextPageToken': 'page-two'})
                return Request({'items': [{'id': 'other-cancelled',
                                           'status': 'cancelled'}]})
        reader = PagedDestination()
        now = datetime.fromisoformat('2030-11-20T06:20:00+01:00')
        with patch('live_runtime.verified_collection', return_value=((), (source,))):
            result = run_live_tick(self.config, self.journal, now,
                                   Services(object(), reader, None))
        self.assertEqual(result['family']['writes'], 0)
        self.assertEqual(len(reader.calls), 2)
        self.assertEqual(reader.calls[1]['pageToken'], 'page-two')
        self.assertEqual(list((self.journal/'family_intents').glob('*.json')), [])

    def test_active_calendar_intent_one_write_readback_then_reuse(self):
        self._config('active',calendar_write=True)
        reader = CalendarReader(); writer = CalendarWriter(reader)
        source = self._source()
        services = Services(object(),reader,lambda inv: None,calendar_writer=writer)
        now = datetime.fromisoformat('2030-11-20T06:20:00+01:00')
        with patch('live_runtime.verified_collection',return_value=((),(source,))):
            first = run_live_tick(self.config,self.journal,now,services)
            later = run_live_tick(self.config,self.journal,
                datetime.fromisoformat('2030-11-21T06:20:00+01:00'),services)
        self.assertEqual((first['family']['writes'],writer.writes,later['family']['writes']),(1,1,0))
        self.assertGreaterEqual(reader.gets,1)
        records = list((self.journal/'family_intents').glob('*.json'))
        self.assertEqual(len(records),1)
        self.assertEqual(json.loads(records[0].read_text())['readback'],'VERIFIED_COMMITTED')

    def test_published_demo_owner_hash_rejected_for_active_mode(self):
        self._config('active')
        owner = self.config / 'private-access.json'
        value = json.loads(owner.read_text())
        example = json.loads((ROOT/'config/examples/private-access.example.json').read_text())
        value['scrypt_digest_hex'] = example['scrypt_digest_hex']
        owner.write_text(json.dumps(value)); owner.chmod(0o600)
        with self.assertRaisesRegex(Hold,'OWNER_DEMO_CREDENTIAL_BLOCKED'):
            load_family_bundle(self.config)

    def test_read_only_mobile_post_rejected_before_journal_or_provider(self):
        self._config('active')
        path = self.config / 'installation.json'
        value = json.loads(path.read_text()); value['mode'] = 'read_only'
        path.write_text(json.dumps(value)); path.chmod(0o600)
        calls = []
        services = Services(object(),object(),lambda inv:calls.append(inv))
        mobile = LiveMobile(self.config,self.journal,services,
                            clock=lambda:datetime.fromisoformat('2030-11-20T08:00:00+01:00'))
        gate = OwnerGate(mobile,mobile.owner)
        auth = 'Basic ' + base64.b64encode(b'demo-owner:private-test-passphrase-2030').decode()
        status = []
        result = b''.join(gate({'PATH_INFO':'/form/synthetic-token',
            'REQUEST_METHOD':'POST','HTTP_X_FORWARDED_PROTO':'https',
            'HTTP_AUTHORIZATION':auth},lambda code,headers:status.append(code)))
        self.assertTrue(status[0].startswith('403'))
        self.assertEqual(calls,[])
        self.assertEqual(list(self.journal.glob('*.json')),[])

    def test_digest_sent_mobile_two_osa_and_restart_without_duplicate_save(self):
        self._config('active', gmail_send=True, provider_save=True)
        now = datetime.fromisoformat('2030-11-20T07:00:00+01:00')
        app = DemoApplication(self.config,self.journal,clock=lambda:now)
        writer = GmailWriter(); reader = SentReader(writer, now)
        services = Services(reader,CalendarReader(),
            lambda inv: app.providers[inv.question_id],gmail_sender=writer)
        with patch('live_runtime.verified_collection',return_value=(app.invitations,())):
            result = run_live_tick(self.config,self.journal,now,services)
        self.assertTrue(result['digest']['sent'])
        self.assertEqual(writer.sends,1)
        with self.assertRaisesRegex(Hold,'SCHEDULE_NO_RETRY'):
            with patch('live_runtime.verified_collection',return_value=(app.invitations,())):
                run_live_tick(self.config,self.journal,now,services)
        mobile = LiveMobile(self.config,self.journal,services,
                            clock=lambda:datetime.fromisoformat('2030-11-20T08:00:00+01:00'))
        gate = OwnerGate(mobile,mobile.owner)
        token = json.loads(next((self.journal/'digest').glob('*.token.json')).read_text())['token']
        path = '/form/' + token
        auth = 'Basic ' + base64.b64encode(b'demo-owner:private-test-passphrase-2030').decode()
        def request(method, body=b'', authorization=auth, application=gate):
            values = []
            environ = {'PATH_INFO':path,'REQUEST_METHOD':method,
                'HTTP_X_FORWARDED_PROTO':'https', 'HTTP_AUTHORIZATION':authorization,
                'CONTENT_TYPE':'application/x-www-form-urlencoded',
                'CONTENT_LENGTH':str(len(body)), 'wsgi.input':io.BytesIO(body)}
            payload = b''.join(application(environ,lambda status,headers:values.append(status)))
            return values[0],payload.decode()
        self.assertTrue(request('GET')[0].startswith('200'))
        self.assertTrue(request('POST',authorization='')[0].startswith('401'))
        body = urlencode({'d_row-1':'Y','d_row-2':'N','c_row-2':'Synthetic conflict'}).encode()
        first = request('POST',body)
        self.assertEqual(first[1].count('Confirmed with the synthetic provider.'),2)
        self.assertEqual(sum(p.saves for p in app.providers.values()),2)
        restarted = DemoApplication(self.config,self.journal,clock=lambda:now)
        services2 = Services(reader,CalendarReader(),
            lambda inv: restarted.providers[inv.question_id],gmail_sender=writer)
        mobile2 = LiveMobile(self.config,self.journal,services2,
                             clock=lambda:datetime.fromisoformat('2030-11-20T08:00:00+01:00'))
        replay = request('POST',body,application=OwnerGate(mobile2,mobile2.owner))
        self.assertEqual(replay[1].count('Earlier answer remains confirmed; no new Save.'),2)
        self.assertEqual(sum(p.saves for p in restarted.providers.values()),0)
        with patch('live_runtime.verified_collection',return_value=(restarted.invitations,())):
            next_digest = run_live_tick(self.config,self.journal,
                datetime.fromisoformat('2030-11-21T07:00:00+01:00'),services2)
        self.assertEqual(next_digest['digest'],{'pending':0,'sent':False})
        self.assertEqual(writer.sends,1)


if __name__ == '__main__': unittest.main()
