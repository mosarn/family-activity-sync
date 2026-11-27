"""Narrow live wiring for the staged readers, OSA engine and Family planner.

This module creates no OAuth grant. Every remote client comes from a private
reader/sender/writer token or is injected by a test. A Gmail From match is only
a candidate; the exact personal page must independently verify identity.
"""
from __future__ import annotations

import argparse
import hmac
import os
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from wsgiref.simple_server import make_server
from zoneinfo import ZoneInfo

from demo_server import QuietHandler
from family_calendar import (AbsenceJournal, CalendarOnlyActivity, FamilyJournal,
                             execute_one, load_production_owned, observe_absences, plan)
from family_rsvp import Hold, Journal
from gmail_sent import GmailSentVerifier
from google_readonly import load_services
from mobile_digest import MobileDigestForm
from private_access import OwnerGate, load_owner, require_real_owner
from sportadmin_adapter import validate_invitation as valid_sportadmin
from svenskalag_adapter import validate_invitation as valid_svenskalag
from v01_integration import (GoogleFamilyTransport, collect_sources, due_jobs,
    load_family_bundle, load_sent_bundle, load_writer_services,
    provider_for_installation, run_due_once, send_digest_once,
    verified_no_bindings)


@dataclass(frozen=True, repr=False)
class Services:
    gmail_reader: object
    calendar_reader: object
    provider_for: object
    gmail_sender: object | None = None
    calendar_writer: object | None = None


def load_private_services(config_root: Path, installation, sv, sp) -> Services:
    """Reuse staged Google loaders; never fall back to production credentials."""
    config_root = Path(config_root)
    gmail, calendar = load_services(
        config_root / installation.credentials['google_reader_token'],
        calendar_only=(installation.mode == 'read_only' and not installation.provider_inspection))
    writers = load_writer_services(installation, config_root) if any(
        installation.writes[k] for k in ('gmail_send', 'calendar_write')) else {}
    provider_for = (provider_for_installation(installation, config_root, sv, sp)
                    if installation.provider_inspection else None)
    return Services(gmail, calendar, provider_for,
        writers.get('gmail'), writers.get('calendar'))


def verified_collection(google, sv, sp, family, services: Services, *, now: datetime,
                        provider_inspection=True, unclassified_out=None,
                        source_reads_out=None, include_calendar_only=True,
                        direct_presence_out=None, direct_reader=None):
    """Require an exact independent provider page before accepting mail data."""
    def exact_page(message_id, provider, sender, invitation):
        observation = services.provider_for(invitation).inspect(invitation)
        return observation.status in {'PENDING', 'YES', 'NO'} and bool(observation.member_id)
    return collect_sources(services.gmail_reader, services.calendar_reader,
        google, family, sv, sp, now=now, authenticated_message=exact_page,
        provider_inspection=provider_inspection, unclassified_out=unclassified_out,
        source_reads_out=source_reads_out, include_calendar_only=include_calendar_only,
        direct_presence_out=direct_presence_out, direct_reader=direct_reader)


def _private_subdir(root: Path, name: str) -> Path:
    root = Path(root)
    if root.is_symlink() or not root.is_dir() or root.stat().st_mode & 0o077:
        raise Hold('LIVE_PRIVATE_JOURNAL_REQUIRED')
    path = root / name
    path.mkdir(mode=0o700, exist_ok=True)
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise Hold('LIVE_PRIVATE_JOURNAL_REQUIRED')
    return path


def _verified_no(sources, invitations, journal: Journal):
    bindings = []
    for source in sources:
        if isinstance(source, CalendarOnlyActivity):
            continue
        matches = [inv for inv in invitations if inv.child_id == source.child_id
                   and inv.activity == source.activity and inv.starts_at == source.start
                   and inv.location == source.location]
        if len(matches) > 1:
            raise Hold('NO_BINDING_AMBIGUOUS')
        if not matches:
            continue
        inv = matches[0]
        record = journal.read(inv)
        if not isinstance(record, dict) or record.get('decision') != 'NO':
            continue
        bindings.append({'source_identity': source.identity,
            'source_ical_uid': source.ical_uid, 'question_id': inv.question_id,
            'child_id': source.child_id, 'activity': source.activity,
            'starts_at': source.start.isoformat(), 'location': source.location})
    return verified_no_bindings(sources, invitations, bindings, journal)


def run_live_tick(config_root: Path, journal_root: Path, now: datetime,
                  services: Services):
    """One scheduled minute. Each job re-reads source and destination fresh."""
    config_root, journal_root = Path(config_root), Path(journal_root)
    installation, google, sv, sp, family = load_family_bundle(config_root)
    if installation.mode not in {'read_only', 'active'} or now.tzinfo is None:
        raise Hold('LIVE_MODE_OR_CLOCK_INVALID')
    production_owned = load_production_owned(
        config_root / 'production-owned-readonly.json', family)
    if ((services.gmail_reader is not None
         and services.gmail_reader is services.gmail_sender)
            or (services.calendar_reader is not None
                and services.calendar_reader is services.calendar_writer)):
        raise Hold('LIVE_CLIENT_SEPARATION_REQUIRED')
    schedule_root = _private_subdir(journal_root, 'schedule')
    family_root = _private_subdir(journal_root, 'family_intents')
    digest_root = _private_subdir(journal_root, 'digest')
    rsvp = Journal(journal_root)
    family_journal = FamilyJournal(family_root)
    absence_journal = (AbsenceJournal(_private_subdir(journal_root, 'family_absence'))
                       if family.calendar_only_sources else None)

    def read(*, include_calendar_only=True):
        unclassified = [] if (installation.mode == 'read_only'
                              and not installation.provider_inspection) else None
        source_reads = {}
        direct_presence = {}
        invitations, activities = verified_collection(
            google, sv, sp, family, services, now=now,
            provider_inspection=installation.provider_inspection,
            unclassified_out=unclassified, source_reads_out=source_reads,
            direct_presence_out=direct_presence,
            include_calendar_only=include_calendar_only)
        if any(state != 'complete' for state in source_reads.values()):
            raise Hold('FAMILY_SOURCE_INCOMPLETE')
        return invitations, activities, tuple(unclassified or ()), source_reads, direct_presence

    def collect():
        invitations, activities, unclassified, _, _ = read()
        result = {'invitations': len(invitations), 'activities': len(activities)}
        if installation.mode == 'read_only' and not installation.provider_inspection:
            result['unclassified_holds'] = len(unclassified)
        return result

    def family_job():
        invitations, sources, unclassified, source_reads, direct_presence = read()
        transport = GoogleFamilyTransport(family, services.calendar_reader,
                                           services.calendar_writer, installation=installation)
        destination = transport.list_events()
        absent = observe_absences(family, sources, destination, source_reads,
            direct_presence, absence_journal, family_journal, now=now)
        sources = (*sources, *absent)
        no = _verified_no(sources, invitations, rsvp)
        actions = plan(family, sources, destination, source_complete=True,
            destination_complete=True, no_bindings=no, rsvp_journal=rsvp,
            family_journal=family_journal, production_owned=production_owned)
        writable = [(source, action) for source, action in zip(sources, actions)
                    if action.operation in {'CREATE', 'UPDATE', 'CANCEL'}]
        if unclassified and installation.enabled('calendar_write'):
            raise Hold('FAMILY_SOURCE_UNCLASSIFIED')
        if installation.enabled('calendar_write') and writable:
            if services.calendar_writer is None:
                raise Hold('CALENDAR_WRITER_REQUIRED')
            source, action = writable[0]  # bounded: at most one write per daily run
            execute_one(family, source, action, transport, family_journal,
                source_complete=True, destination_complete=True,
                no_bindings=no, rsvp_journal=rsvp,
                production_owned=production_owned)
        result = {'sources': len(sources), 'planned': len(actions),
                'writes': int(installation.enabled('calendar_write') and bool(writable)),
                'holds': sum(a.operation == 'HOLD' for a in actions) + len(unclassified)}
        if installation.mode == 'read_only' and not installation.provider_inspection:
            result['unclassified_holds'] = len(unclassified)
        return result

    def digest_job():
        invitations, _, _, _, _ = read(include_calendar_only=False)
        if not installation.provider_inspection:
            return {'pending': 0, 'sent': False}
        pending = []
        providers = []
        for inv in invitations:
            prior = rsvp.read(inv)
            if prior is not None:
                if (isinstance(prior, dict) and prior.get('phase') == 'COMMITTED'
                        and prior.get('submission_diagnostic') == 'VERIFIED_COMMITTED'
                        and prior.get('decision') in {'YES','NO'}):
                    continue
                raise Hold('DIGEST_RSVP_UNCERTAIN_NO_RETRY')
            observation = services.provider_for(inv).inspect(inv)
            if observation.status == 'PENDING' and observation.controls and now < min(inv.deadline, inv.starts_at):
                pending.append(inv)
                sv_ok, sp_ok = valid_svenskalag(sv, inv), valid_sportadmin(sp, inv)
                if sv_ok == sp_ok:
                    raise Hold('DIGEST_PROVIDER_AMBIGUOUS')
                providers.append('Svenskalag' if sv_ok else 'SportAdmin')
        if not installation.enabled('gmail_send'):
            return {'pending': len(pending), 'sent': False}
        if not installation.enabled('provider_save') or services.gmail_sender is None:
            raise Hold('DIGEST_SUBMIT_UNAVAILABLE')
        if not pending:
            return {'pending': 0, 'sent': False}
        path, _ = send_digest_once(installation, tuple(pending), tuple(providers),
            services.gmail_sender, services.gmail_reader, digest_root,
            now=now, token=secrets.token_urlsafe(32),
            provider_configs={'Svenskalag': sv, 'SportAdmin': sp},
            provider_for=services.provider_for)
        return {'pending': len(pending), 'sent': path.is_file()}

    return run_due_once(installation, now, schedule_root,
        {'collect': collect, 'family': family_job, 'digest': digest_job})


class LiveMobile:
    """Reuse the existing mobile form, exact Sent proof and owner gate."""
    def __init__(self, config_root: Path, journal_root: Path, services: Services, *, clock=None):
        self.config_root, self.journal_root, self.services = Path(config_root), Path(journal_root), services
        self.installation, _, self.sv, self.sp, _ = load_family_bundle(config_root)
        if self.installation.mode not in {'read_only', 'active'}:
            raise Hold('LIVE_MODE_REQUIRED')
        self.owner = load_owner(self.config_root / self.installation.components['owner'])
        require_real_owner(self.owner)
        self.journal = Journal(self.journal_root)
        self.digest_root = _private_subdir(self.journal_root, 'digest')
        self.clock = clock or (lambda: datetime.now(ZoneInfo(self.installation.timezone)))

    def __call__(self, environ, start_response):
        if environ.get('PATH_INFO') == '/health' and environ.get('REQUEST_METHOD') == 'GET':
            body = b'live runtime ready\n'
            start_response('200 OK', [('Content-Type','text/plain'), ('Content-Length',str(len(body)))])
            return [body]
        if not self.installation.provider_inspection:
            return self._deny(start_response)
        if environ.get('REQUEST_METHOD') == 'POST' and not self.installation.enabled('provider_save'):
            return self._deny(start_response)
        local_now = self.clock()
        for day in (local_now.date(), (local_now - timedelta(days=1)).date()):
            try:
                manifest, digest, token, invitations, _ = load_sent_bundle(self.digest_root, day.isoformat())
            except Hold:
                continue
            if not hmac.compare_digest(environ.get('PATH_INFO',''), '/form/' + token):
                continue
            verifier = GmailSentVerifier(self.services.gmail_reader,
                sender=self.installation.sender, recipient=self.installation.recipient,
                form_base=self.installation.form_base)
            form = MobileDigestForm(config=self.sv, sportadmin_config=self.sp,
                journal=self.journal, manifest_path=manifest, manifest_sha256=digest,
                token=token, invitations=invitations, provider_for=self.services.provider_for,
                clock=self.clock,
                owner_login=self.owner.owner_login, sent_verifier=verifier)
            return form(environ, start_response)
        return self._deny(start_response, status='404 Not Found')

    @staticmethod
    def _deny(start_response, status='403 Forbidden'):
        body = b'Unavailable\n'
        start_response(status, [('Content-Type','text/plain'), ('Content-Length',str(len(body))),
                                ('Cache-Control','no-store')])
        return [body]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('service', choices=('scheduler','mobile'))
    args = parser.parse_args()
    root = Path(os.environ['FAS_CONFIG_ROOT'])
    journal = Path(os.environ['FAS_JOURNAL_ROOT'])
    installation, _, sv, sp, _ = load_family_bundle(root)
    if installation.mode not in {'read_only','active'}:
        raise SystemExit('LIVE_MODE_REQUIRED')
    if args.service == 'mobile' and not installation.provider_inspection:
        raise SystemExit('GOOGLE_ONLY_MOBILE_DISABLED')
    services = load_private_services(root, installation, sv, sp)
    if args.service == 'mobile':
        app = LiveMobile(root, journal, services)
        gate = OwnerGate(app, app.owner)
        port = int(os.environ.get('FAS_PORT','8080'))
        with make_server('0.0.0.0', port, gate, handler_class=QuietHandler) as server:
            print('private mobile listening', flush=True)
            server.serve_forever()
    else:
        last_minute = None
        while True:
            now = datetime.now(ZoneInfo(installation.timezone))
            minute = now.strftime('%Y-%m-%dT%H:%M%z')
            if minute != last_minute:
                last_minute = minute
                if due_jobs(installation, now):
                    try:
                        result = run_live_tick(root, journal, now, services)
                        print({k: {'status': 'DONE'} for k in result}, flush=True)
                    except Hold as exc:
                        print({'status': 'HOLD', 'reason': str(exc)}, flush=True)
            time.sleep(5)


if __name__ == '__main__':
    main()
