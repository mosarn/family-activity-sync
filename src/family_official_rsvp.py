"""One opt-in daily chain: shared Family Digest plus one owner-only OSA request.

Reuses public Gmail intake, exact provider adapters, mobile form, single-answer
journal and independent Sent/provider readback. No timer or credential loader.
"""
from __future__ import annotations

import secrets
from datetime import datetime
from pathlib import Path

from digest_svenskalag import _adapter
from family_digest_delivery import send_once as send_family_digest
from family_rsvp import Hold, Journal
from gmail_sent import GmailSentVerifier
from mobile_digest import MobileDigestForm
from rsvp_failure_alert import alert_once
from v01_integration import (Installation, collect_sources, load_sent_bundle,
                             send_digest_once as send_osa_request)


def collect_invitations(gmail_reader, calendar_reader, google_config, family_config,
                        svenskalag_config, sportadmin_config, *, now: datetime,
                        authenticated_message):
    """Use existing complete Gmail/Calendar intake and explicit sender proof."""
    if authenticated_message is None:
        raise Hold('GMAIL_SENDER_AUTHENTICATION_REQUIRED')
    invitations, _ = collect_sources(
        gmail_reader, calendar_reader, google_config, family_config,
        svenskalag_config, sportadmin_config, now=now,
        authenticated_message=authenticated_message, include_calendar_only=False)
    return invitations


def run_day(installation: Installation, delivery_config: dict,
            invitations: tuple, provider_configs: dict, provider_for,
            gmail_writer, sent_reader, *, preview: Path, state: Path,
            digest_journal: Path, rsvp_journal: Path, now: datetime,
            authorized: bool = False, form_token: str | None = None):
    """Preflight both providers, then send one Digest and at most one OSA mail.

    A partial or uncertain send stays journaled. Nothing is retried in this call.
    """
    if (authorized is not True or delivery_config.get('enabled') is not True
            or not installation.enabled('gmail_send')
            or not installation.enabled('provider_save')
            or installation.enabled('calendar_write')
            or installation.sender != delivery_config['gmail']['sender']
            or installation.recipient != delivery_config['rsvp']['recipients'][0]
            or installation.recipient not in delivery_config['daily_digest']['recipients']
            or not installation.form_base.startswith('https://')
            or gmail_writer is sent_reader or now.tzinfo is None):
        raise Hold('OFFICIAL_RSVP_DISABLED_OR_CONFIG_MISMATCH')
    if (type(invitations) not in (tuple, list)
            or len({inv.question_id for inv in invitations}) != len(invitations)
            or set(provider_configs) != {'Svenskalag', 'SportAdmin'}):
        raise Hold('OFFICIAL_INVITATIONS_INVALID')
    statuses, pending, names = [], [], []
    requests = Journal(rsvp_journal)
    for inv in invitations:
        matches = [name for name, config in provider_configs.items()
                   if _adapter(config, inv) == (name, True)]
        if len(matches) != 1:
            raise Hold('OFFICIAL_INVITATION_IDENTITY_INVALID')
        name = matches[0]
        try:
            observed = provider_for(inv).inspect(inv)
        except Exception:
            raise Hold('OFFICIAL_PROVIDER_PREFLIGHT_UNCERTAIN') from None
        if observed.status not in ('PENDING', 'YES', 'NO') or not observed.member_id:
            raise Hold('OFFICIAL_PROVIDER_STATUS_UNVERIFIED')
        open_now = now < min(inv.deadline, inv.starts_at)
        status = ('DEADLINE_PASSED' if observed.status == 'PENDING' and not open_now
                  else observed.status)
        statuses.append({'question_id': inv.question_id, 'provider': name,
                         'child': inv.child_name, 'activity': inv.activity,
                         'starts_at': inv.starts_at.isoformat(), 'status': status})
        if status == 'PENDING':
            if not observed.controls:
                raise Hold('OFFICIAL_PROVIDER_CONTROLS_UNVERIFIED')
            prior = requests.read(inv)
            if prior is None:
                pending.append(inv)
                names.append(name)
            elif not isinstance(prior, dict) or prior.get('phase') != 'REQUEST_SENT':
                raise Hold('OFFICIAL_RSVP_JOURNAL_REVIEW_REQUIRED')
    digest = send_family_digest(
        gmail_writer, sent_reader, config=delivery_config, preview=preview,
        state=state, journal=digest_journal, now=now, authorized=True,
        official_statuses=tuple(statuses))
    request = None
    if pending:
        token = form_token if form_token is not None else secrets.token_urlsafe(32)
        request = send_osa_request(
            installation, tuple(pending), tuple(names), gmail_writer, sent_reader,
            rsvp_journal, now=now, token=token,
            provider_configs=provider_configs, provider_for=provider_for)
    return {'digest': digest, 'osa_request': request,
            'official_statuses': tuple(statuses)}


def run_from_sources(installation: Installation, delivery_config: dict,
                     gmail_reader, calendar_reader, google_config, family_config,
                     svenskalag_config, sportadmin_config, authenticated_message,
                     provider_for, gmail_writer, sent_reader, *, preview: Path,
                     state: Path, digest_journal: Path, rsvp_journal: Path,
                     now: datetime, authorized: bool = False,
                     form_token: str | None = None):
    """One entry from complete read-only intake to both controlled mail types."""
    if (authorized is not True or delivery_config.get('enabled') is not True
            or not installation.enabled('gmail_send')
            or not installation.enabled('provider_save')
            or installation.enabled('calendar_write')):
        raise Hold('OFFICIAL_RSVP_DISABLED_OR_CONFIG_MISMATCH')
    invitations = collect_invitations(
        gmail_reader, calendar_reader, google_config, family_config,
        svenskalag_config, sportadmin_config, now=now,
        authenticated_message=authenticated_message)
    return run_day(installation, delivery_config, invitations,
                   {'Svenskalag': svenskalag_config,
                    'SportAdmin': sportadmin_config}, provider_for,
                   gmail_writer, sent_reader, preview=preview, state=state,
                   digest_journal=digest_journal, rsvp_journal=rsvp_journal,
                   now=now, authorized=True, form_token=form_token)


def mobile_form(installation: Installation, rsvp_journal: Path, day: str,
                *, sent_reader, svenskalag_config, sportadmin_config,
                provider_for, clock, owner_login: str, warning_gmail=None):
    """Rebuild the existing 25-hour mobile form from one verified OSA SENT bundle."""
    path, digest, token, invitations, _ = load_sent_bundle(rsvp_journal, day)
    verifier = GmailSentVerifier(sent_reader, sender=installation.sender,
                                 recipient=installation.recipient,
                                 form_base=installation.form_base)
    warning = (None if warning_gmail is None else
               lambda token, fields, failures: alert_once(
                   token, fields, failures, root=rsvp_journal,
                   gmail=warning_gmail, sender=installation.sender,
                   recipient=installation.recipient))
    return MobileDigestForm(config=svenskalag_config,
                            sportadmin_config=sportadmin_config,
                            journal=Journal(rsvp_journal),
                            manifest_path=path, manifest_sha256=digest, token=token,
                            invitations=invitations, provider_for=provider_for,
                            clock=clock, owner_login=owner_login,
                            sent_verifier=verifier, failure_alert=warning)
