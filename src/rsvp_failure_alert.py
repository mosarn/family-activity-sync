"""One owner-only warning attempt for unconfirmed mobile provider outcomes.

Adapted from private A03's at-most-once alert. Transport is injected and no
provider URL, form token or private credential is stored in the warning record.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from pathlib import Path

from family_digest_delivery import _publish
from family_rsvp import Hold, Journal


def _label(value):
    value = re.sub(r'\s+', ' ', str(value)).strip()
    return value[:120] if not re.search(r'https?://|[<>@]', value, re.I) else 'Activity'


def alert_once(token, fields, failures, *, root: Path, gmail, sender: str,
               recipient: str) -> str:
    if not failures:
        return 'NOT_NEEDED'
    if (not isinstance(token, str) or not token or not sender or not recipient
            or gmail is None):
        raise Hold('ALERT_CONFIG_INVALID')
    canonical = json.dumps(fields, sort_keys=True, separators=(',', ':'))
    key = hashlib.sha256((token + ':' + canonical).encode()).hexdigest()
    journal = Journal(root)
    path = journal.root / ('mobile-alert-' + key + '.json')
    with journal.locked():
        if path.exists() or path.is_symlink():
            return 'ALREADY_ATTEMPTED'
        record = {'schema': 1, 'kind': 'FAMILY_MOBILE_PROVIDER_FAILURE_ALERT',
                  'phase': 'DISPATCH_RESERVED', 'failure_count': len(failures),
                  'reserved_at': datetime.now(timezone.utc).isoformat()}
        _publish(path, record, new=True)
    message = EmailMessage()
    message['From'], message['To'] = sender, recipient
    message['Subject'] = 'Action needed: activity response not confirmed'
    message['Date'] = format_datetime(datetime.now(timezone.utc))
    message['Message-ID'] = make_msgid(idstring='alert-' + key[:16],
                                        domain=sender.split('@', 1)[1])
    lines = ['One or more activity responses could not be confirmed with the provider.',
             'Please check the current status directly. No automatic retry will occur.', '']
    for child, activity, choice in failures:
        lines.append(f'- {_label(child)} | {_label(activity)} | {choice}: not confirmed')
    message.set_content('\n'.join(lines), charset='utf-8')
    try:
        result = gmail.users().messages().send(userId='me', body={
            'raw': base64.urlsafe_b64encode(message.as_bytes()).decode(),
        }).execute(num_retries=0)
        if not isinstance(result, dict) or not result.get('id'):
            raise ValueError
        record.update(phase='SENT', gmail_id=result['id'],
                      sent_at=datetime.now(timezone.utc).isoformat())
        _publish(path, record, new=False)
        return 'SENT'
    except Exception:
        return 'UNCERTAIN_NO_RETRY'
