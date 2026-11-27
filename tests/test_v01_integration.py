"""Synthetic installation wiring; no real Google or provider traffic."""
from __future__ import annotations

import base64
import json
import tempfile
import unittest
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from email import message_from_bytes
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from family_rsvp import Hold
from family_calendar import load_config as load_family, activity_from_event, plan, execute_one, FamilyJournal
from family_calendar_demo import SyntheticCalendar
from google_readonly import load_config as load_google
from sportadmin_adapter import load_config as load_sportadmin
from svenskalag_adapter import load_config as load_svenskalag, parse_invitation as parse_svenskalag
from v01_integration import (Installation, GoogleFamilyTransport, GuardedProvider, collect_sources,
                             due_jobs, load_installation, load_family_bundle, run_due_once, send_digest_once, verified_no_bindings, load_sent_bundle,
                             provider_for_installation, load_writer_services)
from demo_server import DemoApplication
from gmail_sent import GmailSentVerifier
from mobile_digest import MobileDigestForm
from provider_browser import PlaywrightPageFactory

ROOT = Path(__file__).resolve().parents[1]
ZONE = ZoneInfo('Europe/Stockholm')
TOKEN = 'synthetic-v01-form-token-123456789'

class Request:
    def __init__(self, value): self.value=value; self.headers={}
    def execute(self, **kwargs):
        assert kwargs == {'num_retries': 0}
        return self.value

class FakeGmail:
    def __init__(self): self.sent=None; self.saves=0
    def users(self): return self
    def messages(self): return self
    def send(self, **kwargs):
        assert kwargs['userId']=='me'
        self.saves+=1
        self.sent=message_from_bytes(base64.urlsafe_b64decode(kwargs['body']['raw']))
        return Request({'id':'synthetic-sent-1','threadId':'synthetic-thread-1'})
    def get(self, **kwargs):
        assert kwargs['format']=='full' and kwargs['id']=='synthetic-sent-1'
        parts=[]
        for part in self.sent.walk():
            if part.get_content_type() in ('text/plain','text/html'):
                parts.append({'mimeType':part.get_content_type(),'body':{
                    'data':base64.urlsafe_b64encode(part.get_payload(decode=True)).decode()}})
        headers=[{'name':name,'value':self.sent[name]} for name in ('From','To','Subject','Message-ID')]
        return Request({'id':'synthetic-sent-1','threadId':'synthetic-thread-1',
                        'labelIds':['SENT'],'internalDate':str(int(datetime(2030,11,20,9,tzinfo=ZONE).timestamp()*1000)),
                        'payload':{'headers':headers,'parts':parts}})

class FakeSentReader:
    def __init__(self, writer): self.writer=writer
    def users(self): return self
    def messages(self): return self
    def get(self, **kwargs): return self.writer.get(**kwargs)

class FakeCalendarReader:
    def __init__(self): self.events_data=[]; self.calls=0
    def events(self): return self
    def list(self, **kwargs):
        self.calls+=1
        return Request({'items':self.events_data,'nextPageToken':None})
    def get(self, **kwargs):
        rows=[v for v in self.events_data if v['id']==kwargs['eventId']]
        return Request(rows[0] if len(rows)==1 else {})

class FakeCalendarWriter:
    def __init__(self, reader): self.reader=reader; self.writes=0
    def events(self): return self
    def insert(self, **kwargs):
        self.writes+=1
        self.reader.events_data.append({'id':kwargs['body']['id'],'etag':'synthetic-etag',
                                        'status':'confirmed',**kwargs['body']})
        return Request({})
    def patch(self, **kwargs):
        self.writes+=1
        for row in self.reader.events_data:
            if row['id']==kwargs['eventId']: row.update(kwargs['body'])
        return Request({})

class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='fas-v01-')
        self.root=Path(self.tmp.name)/'private'; self.root.mkdir(mode=0o700)
        self.journal=self.root/'journal'; self.journal.mkdir(mode=0o700)
        self.conf=self.root/'config'; self.conf.mkdir(mode=0o700)
        for name in ('demo','svenskalag','sportadmin','family','installation','google-readonly','private-access'):
            src=ROOT/'config/examples'/f'{name}.example.json'
            dest=self.conf/f'{name}.json'; dest.write_bytes(src.read_bytes()); dest.chmod(0o600)
    def tearDown(self): self.tmp.cleanup()

    def test_private_installation_and_schedule_fail_closed(self):
        config=load_installation(self.conf/'installation.json')
        self.assertEqual(config.mode,'demo')
        self.assertEqual(load_family_bundle(self.conf)[0],config)
        self.assertFalse(config.enabled('gmail_send'))
        now=datetime(2030,11,20,7,0,tzinfo=ZONE)
        self.assertEqual(due_jobs(config,now),('digest',))
        called=[]
        handlers={j:(lambda j=j: called.append(j) or 'PASS') for j in ('collect','family','digest')}
        self.assertEqual(run_due_once(config,now,self.journal,handlers),{'digest':'PASS'})
        with self.assertRaisesRegex(Hold,'SCHEDULE_NO_RETRY'):
            run_due_once(config,now,self.journal,handlers)
        self.assertEqual(called,['digest'])
        bad=json.loads((self.conf/'installation.json').read_text()); bad['mode']='active'
        p=self.conf/'bad.json';p.write_text(json.dumps(bad));p.chmod(0o600)
        with self.assertRaisesRegex(Hold,'INSTALLATION_CONFIG_INVALID'): load_installation(p)

    def test_browser_host_boundary_and_private_session(self):
        class Context:
            def __init__(self): self.handler=None
            def route(self, pattern, handler): self.handler=handler
            def new_page(self): return object()
            def close(self): pass
        class Browser:
            def __init__(self,context): self.context=context
            def new_context(self,**kwargs): return self.context
            def close(self): pass
        class PW:
            def __init__(self,context): self.chromium=self; self.context=context
            def __enter__(self): return self
            def __exit__(self,*args): pass
            def launch(self,**kwargs): return Browser(self.context)
        class Route:
            def __init__(self,url):
                self.request=type('Request',(),{'url':url})(); self.action=None
            def continue_(self): self.action='allowed'
            def abort(self): self.action='blocked'
        context=Context()
        factory=PlaywrightPageFactory(('portal.example.invalid',),
                                      playwright_factory=lambda:PW(context))
        with factory():
            allowed=Route('https://portal.example.invalid/calling/synthetic')
            blocked=Route('https://outside.example.invalid/collect')
            context.handler(allowed);context.handler(blocked)
            self.assertEqual((allowed.action,blocked.action),('allowed','blocked'))
        bad=self.conf/'session.json';bad.write_text('{}');bad.chmod(0o644)
        with self.assertRaisesRegex(Hold,'PROVIDER_PRIVATE_SESSION_REQUIRED'):
            PlaywrightPageFactory(('portal.example.invalid',),storage_state=bad)

    def test_provider_factory_and_writer_scope_gate(self):
        install, _, sv, sp, _ = load_family_bundle(self.conf)
        for name in ('svenskalag_session','sportadmin_session'):
            p=self.conf/install.credentials[name];p.write_text('{}');p.chmod(0o600)
        app=DemoApplication(self.conf,self.journal,
                            clock=lambda:datetime(2030,11,20,9,tzinfo=ZONE))
        factory=provider_for_installation(install,self.conf,sv,sp)
        provider=factory(app.invitations[0])
        with self.assertRaisesRegex(Hold,'PROVIDER_SAVE_DISABLED'):
            provider.save(app.invitations[0],'YES',None,comment='',checkpoint=lambda _:None)
        with self.assertRaisesRegex(Hold,'WRITER_MODE_DISABLED'):
            load_writer_services(install,self.conf)
        active=Installation('active',install.timezone,'family@synthetic.test',
            'parent@synthetic.test','https://family.synthetic.test',install.schedules,
            {'gmail_send':True,'provider_save':True,'calendar_write':True},
            install.components,install.children,install.credentials)
        for name in ('gmail_sender_token','calendar_writer_token'):
            p=self.conf/install.credentials[name];p.write_text('{}');p.chmod(0o600)
        class Credential:
            expired=False;refresh_token=None;valid=True
            @classmethod
            def from_authorized_user_file(cls,path,scopes):
                obj=cls();obj.scopes=scopes;return obj
        services=load_writer_services(active,self.conf,credential_type=Credential,
            request_type=lambda:None,
            builder=lambda api,version,**kwargs:api)
        self.assertEqual(services,{'gmail':'gmail','calendar':'calendar'})
        class WrongScope(Credential):
            @classmethod
            def from_authorized_user_file(cls,path,scopes):
                obj=cls();obj.scopes=['https://example.invalid/wrong'];return obj
        with self.assertRaisesRegex(Hold,'WRITER_SCOPE_INVALID'):
            load_writer_services(active,self.conf,credential_type=WrongScope,
                request_type=lambda:None,builder=lambda *args,**kwargs:None)

    def test_normal_read_only_svenskalag_inspects_without_prefix(self):
        path = self.conf/'svenskalag.json'
        data = json.loads(path.read_text())
        del data['svenskalag_teams'][0]['route_prefix']
        path.write_text(json.dumps(data))
        installation, _, sv, sp, _ = load_family_bundle(self.conf)
        installation = replace(installation, mode='read_only')
        session = self.conf/installation.credentials['svenskalag_session']
        session.write_text('{}'); session.chmod(0o600)
        url = 'https://club.example.invalid/anmalan/synthetic123'
        html = ("Barn A är kallad till: Träning, tor 21 nov kl. 17:00 "
                "(Samling: 16:45) Plats: Exempelhallen Svara senast ons 20 nov "
                "kl. 12:00. Kan du närvara? Svara på: <a href='" + url +
                "'>Svara</a> Denna kallelse är skickad via Svenskalag.se.")
        invitation = parse_svenskalag(sv, sender='Exempel IF - P12',
            subject='Kallelse till Träning, tors 21 nov.', html=html,
            authenticated=True, received_at=datetime(2030,11,19,10,tzinfo=ZONE))
        snapshot = {'page_text':
                    'Barn A Exempel IF P12 Träning Exempelhallen torsdag 21 nov, 17:00',
                    'rows': [{'member_id': 'synthetic-member', 'status_rows': ['Barn A Kallad'],
                              'selected': {'yes': 0, 'no': 0},
                              'controls': {'yes': 1, 'no': 1, 'comment': 1, 'save': 1},
                              'badges': [{'text': 'Kallad', 'classes': ['sl-badge']},
                                         {'text': 'Ej svarat', 'classes': ['sl-badge']}]}]}
        class Page:
            url = 'https://club.example.invalid/other/panel'
            def goto(self, target, **kwargs):
                self.entry = target
            def wait_for_function(self, *args, **kwargs):
                pass
            def evaluate(self, *args):
                return snapshot
            def locator(self, *args, **kwargs):
                raise AssertionError('read-only inspection must not access Save')
        page = Page()
        @contextmanager
        def page_factory():
            yield page
        options = []
        def make_factory(*args, **kwargs):
            options.append(kwargs)
            return page_factory
        with patch('v01_integration.PlaywrightPageFactory', side_effect=make_factory):
            provider = provider_for_installation(installation, self.conf, sv, sp)(invitation)
            self.assertEqual(provider.inspect(invitation).status, 'PENDING')
            self.assertEqual(page.entry, url)
            self.assertTrue(options[0]['read_only'])
            self.assertTrue(options[0]['allow_read_resources'])
            with self.assertRaisesRegex(Hold, 'PROVIDER_SAVE_DISABLED'):
                provider.save(invitation, 'YES', None, comment='', checkpoint=lambda _: None)
            snapshot['rows'].append(snapshot['rows'][0])
            with self.assertRaises(Hold):
                provider.inspect(invitation)
        with self.assertRaisesRegex(Hold, 'PERSONAL_ROUTE_UNVERIFIED'):
            provider_for_installation(replace(installation, mode='active'),
                                      self.conf, sv, sp)(invitation)
        active_options = []
        with patch('v01_integration.PlaywrightPageFactory',
                   side_effect=lambda *args, **kwargs:
                       active_options.append(kwargs) or page_factory):
            active_provider = provider_for_installation(
                replace(installation, mode='active'), self.conf,
                load_svenskalag(ROOT/'config/examples/svenskalag.example.json'),
                sp)(invitation)
        self.assertTrue(active_provider.provider.require_route_prefix)
        self.assertFalse(active_options[0]['read_only'])
        self.assertFalse(active_options[0]['allow_read_resources'])

    def test_google_calendar_writer_gate_and_independent_readback(self):
        config=load_family(self.conf/'family.json')
        reader=FakeCalendarReader(); writer=FakeCalendarWriter(reader)
        installation=load_installation(self.conf/'installation.json')
        transport=GoogleFamilyTransport(config,reader,writer,installation=installation)
        with self.assertRaisesRegex(Hold,'CALENDAR_WRITE_DISABLED'):
            transport.create_once('event-1',{'summary':'synthetic'})
        self.assertEqual(writer.writes,0)
        active=Installation('active','Europe/Stockholm','family@synthetic.test',
            'parent@synthetic.test','https://family.synthetic.test',installation.schedules,
            {'gmail_send':True,'provider_save':True,'calendar_write':True},
            installation.components,installation.children,installation.credentials)
        transport=GoogleFamilyTransport(config,reader,writer,installation=active)
        event={'id':'source-1','iCalUID':'uid-1@example.invalid','status':'confirmed',
               'summary':'Träning i Exempelhallen',
               'start':{'dateTime':'2030-11-23T17:00:00+01:00'},
               'end':{'dateTime':'2030-11-23T18:00:00+01:00'},'location':'Exempelhallen'}
        source=activity_from_event(config,config.sources[0].calendar_id,event)
        family_root=self.journal/'family';family_root.mkdir(mode=0o700)
        journal=FamilyJournal(family_root)
        action=plan(config,(source,),transport.list_events(),source_complete=True,
                    destination_complete=True,family_journal=journal)[0]
        self.assertEqual(action.operation,'CREATE')
        execute_one(config,source,action,transport,journal,source_complete=True,
                    destination_complete=True)
        self.assertEqual(writer.writes,1)
        self.assertEqual(journal.committed_create(source.identity)['readback'],'VERIFIED_COMMITTED')
        self.assertEqual(plan(config,(source,),transport.list_events(),source_complete=True,
                              destination_complete=True,family_journal=journal)[0].operation,'REUSE')

    def test_authenticated_gmail_invitation_and_ical_activity_bind(self):
        google=load_google(self.conf/'google-readonly.json')
        family=load_family(self.conf/'family.json')
        sv=load_svenskalag(self.conf/'svenskalag.json')
        sp=load_sportadmin(self.conf/'sportadmin.json')
        row={'provider':'SportAdmin','message_id':'synthetic-invite-1',
             'sender':'sport@example.invalid',
             'subject':'Kallelse Exempel SK P14: Träning 2030-11-21 17:00 för Barn C Exempel',
             'html':"<p>Plats: Exempelhallen Svara senast: 2030-11-20 12:00 <a href='https://portal.example.invalid/calling/11111111-1111-4111-8111-111111111111'>Svara</a></p>",
             'internal_date':str(int(datetime(2030,11,19,10,tzinfo=ZONE).timestamp()*1000))}
        event={'calendar_id':family.sources[0].calendar_id,'kind':'ical_subscription',
               'event_id':'synthetic-source-1','ical_uid':'uid-1@example.invalid',
               'summary':'Träning i Exempelhallen','status':'confirmed',
               'start':{'dateTime':'2030-11-23T17:00:00+01:00'},
               'end':{'dateTime':'2030-11-23T18:00:00+01:00'},'location':'Exempelhallen'}
        now=datetime(2030,11,19,11,tzinfo=ZONE)
        with patch('v01_integration.read_gmail',return_value=(row,)), patch('v01_integration.read_calendars',return_value=(event,)):
            invitations,activities=collect_sources(None,None,google,family,sv,sp,now=now,
                authenticated_message=lambda mid,provider,sender,inv: True)
            self.assertEqual((len(invitations),len(activities)),(1,1))
            self.assertEqual(invitations[0].child_id,'child-c')
            self.assertEqual(activities[0].calendar_id,family.sources[0].calendar_id)
            with self.assertRaisesRegex(Hold,'SENDER_UNVERIFIED'):
                collect_sources(None,None,google,family,sv,sp,now=now,
                    authenticated_message=lambda mid,provider,sender,inv: False)

    def test_shared_calendar_event_is_collected_once_for_exact_child(self):
        google=load_google(self.conf/'google-readonly.json')
        family=load_family(self.conf/'family.json')
        first=replace(family.sources[0], provider='SportAdmin', child_id='child-a',
                      training_prefixes=('Träning - Group A',), match_prefixes=())
        second=replace(first, child_id='child-c',
                       training_prefixes=('Träning - Trampolin träning onsdag',))
        family=replace(family, sources=(first, second))
        event={'calendar_id':first.calendar_id,'kind':'ical_subscription',
               'event_id':'shared-one','ical_uid':'shared-one@example.invalid',
               'summary':'Träning - Group A','status':'confirmed',
               'start':{'dateTime':'2030-11-23T17:00:00+01:00'},
               'end':{'dateTime':'2030-11-23T18:00:00+01:00'},'location':'Synthetic hall'}
        with patch('v01_integration.read_gmail',return_value=()), \
             patch('v01_integration.read_calendars',return_value=(event,)):
            invitations,activities=collect_sources(None,None,google,family,None,None,
                now=datetime(2030,11,19,11,tzinfo=ZONE),
                authenticated_message=lambda *args: True, provider_inspection=False)
        self.assertEqual(invitations,())
        self.assertEqual(len(activities),1)
        self.assertEqual(activities[0].child_id,'child-a')

    def test_calendar_only_collection_skips_gmail_but_provider_mode_keeps_it(self):
        google=load_google(self.conf/'google-readonly.json')
        family=load_family(self.conf/'family.json')
        now=datetime(2030,11,19,11,tzinfo=ZONE)
        with patch('v01_integration.read_gmail',side_effect=AssertionError('Gmail called')) as gm, \
             patch('v01_integration.read_calendars',return_value=()) as cal:
            invitations,activities=collect_sources(None,None,google,family,None,None,
                now=now,authenticated_message=lambda *args: False,
                provider_inspection=False)
        self.assertEqual((invitations,activities),((),()))
        gm.assert_not_called()
        cal.assert_called_once()
        with patch('v01_integration.read_gmail',return_value=()) as gm, \
             patch('v01_integration.read_calendars',return_value=()):
            collect_sources(None,None,google,family,None,None,now=now,
                authenticated_message=lambda *args: False,
                provider_inspection=True)
        gm.assert_called_once()
        with patch('v01_integration.read_gmail',side_effect=Hold('GMAIL_LIST_INCOMPLETE')), \
             patch('v01_integration.read_calendars',side_effect=AssertionError('Calendar called')):
            with self.assertRaisesRegex(Hold,'^GMAIL_LIST_INCOMPLETE$'):
                collect_sources(None,None,google,family,None,None,now=now,
                    authenticated_message=lambda *args: False,
                    provider_inspection=True)
        states={}
        with patch('v01_integration.read_gmail',side_effect=AssertionError('Gmail called')) as gm, \
             patch('v01_integration.read_calendars',side_effect=Hold('CALENDAR_READ_INCOMPLETE')):
            with self.assertRaisesRegex(Hold,'^CALENDAR_READ_INCOMPLETE$'):
                collect_sources(None,None,google,family,None,None,now=now,
                    authenticated_message=lambda *args: False,
                    provider_inspection=False,source_reads_out=states)
        gm.assert_not_called()
        self.assertEqual(states,{'google_calendar':'failed'})

    def test_synthetic_digest_send_and_mobile_osa_replay(self):
        # Reuse the existing two-provider demo to create personal invitations and mobile form.
        app=DemoApplication(self.conf,self.journal,
                            clock=lambda:datetime(2030,11,20,9,tzinfo=ZONE))
        config=Installation('active','Europe/Stockholm','digest@synthetic.test',
                            'family@synthetic.test','https://family.synthetic.test',
                            {'collect':'06:00','family':'06:20','digest':'07:00'},
                            {'gmail_send':True,'provider_save':True,'calendar_write':True},
                            {'google':'google-readonly.json','svenskalag':'svenskalag.json',
                             'sportadmin':'sportadmin.json','family':'family.json','owner':'private-access.json'},
                            (('child-a','Barn A'),('child-c','Barn C')),
                            load_installation(self.conf/'installation.json').credentials)
        default=load_installation(self.conf/'installation.json')
        with self.assertRaisesRegex(Hold,'PROVIDER_SAVE_DISABLED'):
            GuardedProvider(app.providers[app.invitations[0].question_id],default).save(
                app.invitations[0],'YES',None,comment='',checkpoint=lambda _:None)
        writer=FakeGmail(); reader=FakeSentReader(writer)
        path, digest=send_digest_once(config,app.invitations,('Svenskalag','SportAdmin'),
                                      writer,reader,self.journal,now=datetime(2030,11,20,9,tzinfo=ZONE),token=TOKEN,
                                      provider_configs={'Svenskalag':app.svenskalag,'SportAdmin':app.sportadmin},
                                      provider_for=lambda inv:GuardedProvider(app.providers[inv.question_id],config))
        self.assertEqual(json.loads(path.read_text())['phase'],'SENT')
        self.assertEqual(len(digest),64)
        self.assertEqual(writer.saves,1)
        with self.assertRaisesRegex(Hold,'DIGEST_NO_RETRY'):
            send_digest_once(config,app.invitations,('Svenskalag','SportAdmin'),
                             writer,reader,self.journal,now=datetime(2030,11,20,9,tzinfo=ZONE),token=TOKEN,
                                      provider_configs={'Svenskalag':app.svenskalag,'SportAdmin':app.sportadmin},
                                      provider_for=lambda inv:GuardedProvider(app.providers[inv.question_id],config))
        self.assertEqual(writer.saves,1)
        manifest_path, manifest_sha, private_token, private_invitations, providers = load_sent_bundle(
            self.journal, '2030-11-20')
        self.assertEqual((manifest_path,manifest_sha,private_token,providers),
                         (path,digest,TOKEN,('Svenskalag','SportAdmin')))
        verifier=GmailSentVerifier(reader,sender=config.sender,recipient=config.recipient,
                                   form_base=config.form_base)
        def make_form(application):
            return MobileDigestForm(config=application.svenskalag,
                sportadmin_config=application.sportadmin,journal=application.journal,
                manifest_path=manifest_path,manifest_sha256=manifest_sha,token=private_token,
                invitations=private_invitations,
                provider_for=lambda inv:GuardedProvider(application.providers[inv.question_id],config),
                clock=lambda:datetime(2030,11,20,9,tzinfo=ZONE),
                owner_login='demo@example.invalid',sent_verifier=verifier)
        form=make_form(app)
        fields={'d_row-1':['Y'],'d_row-2':['N'],
                'c_row-2':['Syntetiskt förhinder']}
        code, rows, _=form.submit(fields)
        self.assertEqual(code,200)
        self.assertEqual([r.outcome for r in rows],['CONFIRMED','CONFIRMED'])
        code, rows, _=form.submit(fields)
        self.assertEqual([r.outcome for r in rows],['ALREADY_CONFIRMED','ALREADY_CONFIRMED'])
        self.assertEqual([p.saves for p in app.providers.values()],[1,1])
        no_inv=private_invitations[1]
        from family_calendar import Activity
        source=Activity('ical@example.invalid','source-1','uid-1@example.invalid',
                        no_inv.child_id,no_inv.activity,'TRAINING',no_inv.starts_at,
                        no_inv.starts_at.replace(hour=no_inv.starts_at.hour+1),no_inv.location)
        binding={'source_identity':source.identity,'source_ical_uid':source.ical_uid,
                 'question_id':no_inv.question_id,'child_id':no_inv.child_id,
                 'activity':no_inv.activity,'starts_at':no_inv.starts_at.isoformat(),
                 'location':no_inv.location}
        self.assertEqual(verified_no_bindings((source,),private_invitations,(binding,),app.journal),
                         {source.identity:no_inv})
        with self.assertRaisesRegex(Hold,'NO_BINDING_UNVERIFIED'):
            verified_no_bindings((source,),private_invitations,({**binding,'child_id':'wrong'},),app.journal)
        restarted=DemoApplication(self.conf,self.journal,
                                  clock=lambda:datetime(2030,11,20,9,tzinfo=ZONE))
        _,replayed,_=make_form(restarted).submit(fields)
        self.assertEqual([r.outcome for r in replayed],['ALREADY_CONFIRMED','ALREADY_CONFIRMED'])
        self.assertEqual([p.saves for p in restarted.providers.values()],[0,0])

if __name__=='__main__': unittest.main()
