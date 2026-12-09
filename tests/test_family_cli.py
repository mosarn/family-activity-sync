"""Synthetic Family CLI checks; no Google, iCal, provider or writer network."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import socket
import tempfile
from unittest.mock import patch

import pytest
import yaml

from family_calendar import Activity, calendar_only_activity
from family_cli import connect_google, preview, validate
from family_digest_preview import build as build_digest, main as digest_main
from family_rsvp import Hold
from google_readonly import CALENDAR_ONLY_SCOPES
from live_runtime import Services
from v01_integration import load_family_bundle

EXAMPLE = Path(__file__).resolve().parents[1] / 'config/examples/family.example.yaml'
NOW = datetime.fromisoformat('2030-11-23T12:00:00+01:00')


def setup(tmp: Path, *, direct=True):
    private = tmp / 'private'; private.mkdir(mode=0o700)
    data = yaml.safe_load(EXAMPLE.read_text())
    if direct:
        data['sources']['direct_ical'] = [{
            'id': 'personal-feed', 'url_file': 'feed.url', 'children': ['child-a']}]
        (private / 'feed.url').write_text('https://feed.example.invalid/events.ics\n')
        (private / 'feed.url').chmod(0o600)
    source = private / 'family.yaml'
    source.write_text(yaml.safe_dump(data, sort_keys=False)); source.chmod(0o600)
    token = private / 'google-reader-token.json'
    token.write_text(json.dumps({'scopes': list(CALENDAR_ONLY_SCOPES)}))
    token.chmod(0o600)
    return source, private


def fake_collection(*args, **kwargs):
    family = args[3]
    start = datetime.fromisoformat('2030-11-24T17:00:00+01:00')
    end = datetime.fromisoformat('2030-11-24T18:00:00+01:00')
    personal = calendar_only_activity(family, 'personal-feed', uid='uid-a',
        occurrence_id=None, child_ids=('child-a',), original_title='Synthetic practice',
        start=start, end=end, location='Synthetic Hall')
    club = Activity(family.sources[0].calendar_id, 'club-event', 'club-uid', 'child-a',
        'Training synthetic', 'TRAINING', start, end, 'Synthetic Hall')
    kwargs['source_reads_out'].update(google_calendar='complete',
                                     **{'calendar_only:personal-feed': 'complete'})
    return (), (personal, club)


def _services():
    return Services(None, object(), None)


def test_new_family_validate_and_invalid_config():
    with tempfile.TemporaryDirectory() as dirname:
        root = Path(dirname)
        source, _ = setup(root)
        documents = validate(source)
        assert documents['installation.json']['mode'] == 'read_only'
        assert not any(documents['installation.json']['writes'].values())
        data = yaml.safe_load(source.read_text()); data['mode'] = 'active'
        source.write_text(yaml.safe_dump(data)); source.chmod(0o600)
        with pytest.raises(Exception):
            validate(source)


def test_connect_google_calendar_only_private_create_once():
    with tempfile.TemporaryDirectory() as dirname:
        private = Path(dirname) / 'private'; private.mkdir(mode=0o700)
        client = private / 'client.json'
        client.write_text(json.dumps({'installed': {'client_id': 'synthetic-id',
            'client_secret': 'synthetic-secret',
            'auth_uri': 'https://accounts.google.com/o/oauth2/auth',
            'token_uri': 'https://oauth2.googleapis.com/token'}}))
        client.chmod(0o600)
        token = private / 'google-reader-token.json'
        class Credentials:
            valid = True
            refresh_token = 'synthetic-refresh'
            granted_scopes = CALENDAR_ONLY_SCOPES[0]
            scopes = list(CALENDAR_ONLY_SCOPES)
            def to_json(self):
                return json.dumps({'scopes': self.scopes, 'refresh_token': self.refresh_token})
        class Flow:
            @staticmethod
            def from_client_secrets_file(path, scopes):
                assert path == str(client)
                assert scopes == list(CALENDAR_ONLY_SCOPES)
                return Flow()
            def run_local_server(self, **kwargs):
                assert kwargs == {'port': 0, 'open_browser': True,
                                  'timeout_seconds': 600}
                return Credentials()
        connect_google(client, token, flow_type=Flow)
        assert token.stat().st_mode & 0o777 == 0o600
        assert json.loads(token.read_text())['scopes'] == list(CALENDAR_ONLY_SCOPES)
        with pytest.raises(Hold, match='GOOGLE_TOKEN_DESTINATION_UNAVAILABLE'):
            connect_google(client, token, flow_type=Flow)


def test_connect_google_rejects_broad_grant_before_token_creation():
    with tempfile.TemporaryDirectory() as dirname:
        private = Path(dirname) / 'private'; private.mkdir(mode=0o700)
        client = private / 'client.json'
        client.write_text(json.dumps({'installed': {'client_id': 'synthetic-id',
            'client_secret': 'synthetic-secret',
            'auth_uri': 'https://accounts.google.com/o/oauth2/auth',
            'token_uri': 'https://oauth2.googleapis.com/token'}}))
        client.chmod(0o600)
        class Flow:
            @staticmethod
            def from_client_secrets_file(*args):
                return Flow()
            def run_local_server(self, **kwargs):
                class Credentials:
                    valid = True
                    refresh_token = 'synthetic-refresh'
                    granted_scopes = ['https://www.googleapis.com/auth/calendar.events']
                    scopes = list(CALENDAR_ONLY_SCOPES)
                return Credentials()
        token = private / 'google-reader-token.json'
        with pytest.raises(Hold, match='GOOGLE_READER_SCOPE_INVALID'):
            connect_google(client, token, flow_type=Flow)
        assert not token.exists()


def test_connect_google_abort_or_missing_grant_leaves_no_token():
    with tempfile.TemporaryDirectory() as dirname:
        private = Path(dirname) / 'private'; private.mkdir(mode=0o700)
        client = private / 'client.json'
        client.write_text(json.dumps({'installed': {'client_id': 'synthetic-id',
            'client_secret': 'synthetic-secret',
            'auth_uri': 'https://accounts.google.com/o/oauth2/auth',
            'token_uri': 'https://oauth2.googleapis.com/token'}}))
        client.chmod(0o600)
        token = private / 'google-reader-token.json'
        class Aborted:
            @classmethod
            def from_client_secrets_file(cls, *args):
                return cls()
            def run_local_server(self, **kwargs):
                raise TimeoutError('synthetic timeout')
        with pytest.raises(Hold, match='GOOGLE_OAUTH_FAILED'):
            connect_google(client, token, flow_type=Aborted)
        assert not token.exists()
        class MissingGrant(Aborted):
            def run_local_server(self, **kwargs):
                class Credentials:
                    valid = True
                    refresh_token = 'synthetic-refresh'
                    granted_scopes = None
                    scopes = list(CALENDAR_ONLY_SCOPES)
                return Credentials()
        with pytest.raises(Hold, match='GOOGLE_READER_SCOPE_INVALID'):
            connect_google(client, token, flow_type=MissingGrant)
        assert not token.exists()


def test_preview_uses_existing_family_job_and_summarizes_club_candidates():
    with tempfile.TemporaryDirectory() as dirname:
        root = Path(dirname)
        source, private = setup(root)
        with patch('live_runtime.verified_collection', side_effect=fake_collection), \
             patch('live_runtime.GoogleFamilyTransport.list_events', return_value=[]):
            result = preview(source, private / 'preview-1', services=_services(), now=NOW)
        assert result['status'] == 'PASS'
        assert result['selected_for_plan'] == 1
        assert result['verified_personal_invitations'] == 0
        assert result['uncertain_candidates'] == 1
        assert result['source_reads']['family_target'] == 'complete'
        assert result['actions']['CREATE'] == 1
        assert result['external_writes'] == 0
        assert result['source_reads']['google_calendar'] == 'complete'
        report = private / 'preview-1'
        details = json.loads((report / 'private-review.json').read_text())
        assert len(details['activities']) == 1
        assert len(details['uncertain_candidates']) == 1
        html = (report / 'overview.html').read_text()
        assert 'Synthetic practice' in html
        assert 'Uncertain source candidates (not personal activities): 1' in html
        assert 'Training synthetic' not in html
        assert all((report / name).stat().st_mode & 0o777 == 0o600 for name in
            ('attempt.json', 'result.json', 'overview.html', 'private-review.json'))
        assert report.stat().st_mode & 0o777 == 0o700
        with pytest.raises(Hold, match='PREVIEW_ALREADY_EXISTS'):
            preview(source, report, services=_services(), now=NOW)


def test_new_private_family_config_produces_local_digest_html_and_text():
    with tempfile.TemporaryDirectory() as dirname:
        source, private = setup(Path(dirname))
        state = private / 'decisions'; state.mkdir(mode=0o700)
        output = private / 'digest'; output.mkdir(mode=0o700)
        with patch.object(socket.socket, 'connect', side_effect=AssertionError('network forbidden')), \
             patch('live_runtime.verified_collection', side_effect=fake_collection), \
             patch('live_runtime.GoogleFamilyTransport.list_events', return_value=[]):
            result = preview(source, private / 'preview-1', services=_services(), now=NOW)
            assert result['status'] == 'PASS' and result['external_writes'] == 0
            with patch('family_digest_preview.datetime', wraps=datetime) as clock, \
                 patch('sys.argv', ['family-digest-preview', '--preview', str(private / 'preview-1'),
                                    '--state', str(state), '--output', str(output)]):
                clock.now.return_value = NOW
                digest_main()
            view = build_digest(private / 'preview-1', state, NOW)
        display = private / 'preview-1/display.json'
        assert display.stat().st_mode & 0o777 == 0o600
        assert json.loads(display.read_text())['timezone'] == 'Europe/Stockholm'
        assert view['activities'] == 1 and len(view['days']) == 7
        assert 'Synthetic practice' in (output / 'digest.html').read_text()
        assert 'Official RSVP: not shown' in (output / 'digest.txt').read_text()
        assert all((output / name).stat().st_mode & 0o777 == 0o600
                   for name in ('digest.html', 'digest.txt'))
        assert not (state / 'family-decisions.json').exists()


def test_incomplete_source_and_target_report_hold_without_writes():
    with tempfile.TemporaryDirectory() as dirname:
        root = Path(dirname)
        source, private = setup(root)
        def failed_source(*args, **kwargs):
            kwargs['source_reads_out']['google_calendar'] = 'failed'
            raise Hold('CALENDAR_READ_INCOMPLETE')
        with patch('live_runtime.verified_collection', side_effect=failed_source):
            failed = preview(source, private / 'source-hold', services=_services(), now=NOW)
        assert failed['status'] == 'HOLD'
        assert failed['reason'] == 'CALENDAR_READ_INCOMPLETE'
        assert failed['source_reads']['google_calendar'] == 'failed'
        assert failed['actions']['CREATE'] == 0
        with patch('live_runtime.verified_collection', side_effect=fake_collection), \
             patch('live_runtime.GoogleFamilyTransport.list_events',
                   side_effect=Hold('FAMILY_DESTINATION_INCOMPLETE')):
            target = preview(source, private / 'target-hold', services=_services(), now=NOW)
        assert target['status'] == 'HOLD'
        assert target['source_reads']['family_target'] == 'incomplete'
        assert target['actions']['CREATE'] == 0
        assert target['external_writes'] == failed['external_writes'] == 0


def test_write_scope_is_rejected_before_any_preview_output():
    with tempfile.TemporaryDirectory() as dirname:
        root = Path(dirname)
        source, private = setup(root)
        token = private / 'google-reader-token.json'
        token.write_text(json.dumps({'scopes': ['https://www.googleapis.com/auth/calendar.events']}))
        token.chmod(0o600)
        with pytest.raises(Hold, match='GOOGLE_READER_SCOPE_INVALID'):
            preview(source, private / 'preview-1', services=_services(), now=NOW)
        assert not (private / 'preview-1').exists()


def test_injected_writer_client_is_held_without_external_writes():
    with tempfile.TemporaryDirectory() as dirname:
        root = Path(dirname)
        source, private = setup(root)
        writers = Services(None, object(), None, gmail_sender=object())
        result = preview(source, private / 'writer-hold', services=writers, now=NOW)
        assert result['status'] == 'HOLD'
        assert result['reason'] == 'PREVIEW_WRITER_OR_PROVIDER_UNEXPECTED'
        assert result['external_writes'] == 0
        assert result['actions']['CREATE'] == 0
