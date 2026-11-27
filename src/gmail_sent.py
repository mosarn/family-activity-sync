"""Read-only independent Gmail Sent proof for one private Digest manifest.

The injected reader must expose Gmail's messages.get interface. This module
never sends, modifies, or stores a Gmail message or OAuth credential.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parseaddr
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

from family_rsvp import Hold


@dataclass(frozen=True, repr=False)
class SentProof:
    manifest_sha256: str
    gmail_id: str
    thread_id: str
    fingerprint: str

    def __repr__(self):
        return "<SentProof: private values redacted>"


def _header(headers, name: str) -> str | None:
    if not isinstance(headers, list):
        return None
    values = [item.get("value") for item in headers if isinstance(item, dict)
              and str(item.get("name", "")).casefold() == name.casefold()]
    return values[0] if len(values) == 1 and isinstance(values[0], str) else None


def _address(value) -> str | None:
    if not isinstance(value, str) or any(c in value for c in "\r\n,;"):
        return None
    address = parseaddr(value)[1].casefold()
    return address if re.fullmatch(r"[^@\s<>]+@[^@\s<>]+", address) else None


def _text_parts(payload) -> tuple[str, str | None]:
    """Decode bounded full-format Gmail MIME text; reject ambiguous bodies."""
    if not isinstance(payload, dict):
        raise Hold("GMAIL_BODY_UNVERIFIED")
    found = {"text/html": [], "text/plain": []}
    stack = [payload]
    while stack:
        part = stack.pop()
        if not isinstance(part, dict):
            raise Hold("GMAIL_BODY_UNVERIFIED")
        children = part.get("parts", [])
        if not isinstance(children, list) or len(children) > 30:
            raise Hold("GMAIL_BODY_UNVERIFIED")
        stack.extend(children)
        kind = part.get("mimeType")
        if kind not in found:
            continue
        data = part.get("body", {}).get("data")
        if not isinstance(data, str) or len(data) > 350_000:
            raise Hold("GMAIL_BODY_UNVERIFIED")
        try:
            raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
            if len(raw) > 260_000:
                raise ValueError
            found[kind].append(raw.decode("utf-8"))
        except (UnicodeError, ValueError, binascii.Error):
            raise Hold("GMAIL_BODY_UNVERIFIED") from None
    if len(found["text/html"]) != 1 or len(found["text/plain"]) > 1:
        raise Hold("GMAIL_BODY_UNVERIFIED")
    return found["text/html"][0], (found["text/plain"][0]
                                   if found["text/plain"] else None)


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.hrefs.append(dict(attrs).get("href"))


class GmailSentVerifier:
    def __init__(self, reader, *, sender: str, recipient: str, form_base: str):
        self.reader = reader
        self.sender = _address(sender)
        self.recipient = _address(recipient)
        parts = urlsplit(form_base)
        if (not self.sender or not self.recipient or parts.scheme != "https"
                or not parts.hostname or parts.username or parts.password
                or parts.port is not None or parts.query or parts.fragment
                or not re.fullmatch(r"(?:/[A-Za-z0-9_-]+)*", parts.path)):
            raise Hold("GMAIL_CONFIG_INVALID")
        self.form_base = form_base.rstrip("/")

    def verify(self, manifest_path: Path, manifest_sha256: str,
               token: str) -> SentProof:
        path = Path(manifest_path)
        if (not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077
                or path.parent.is_symlink() or path.parent.stat().st_mode & 0o077
                or not isinstance(manifest_sha256, str)
                or not isinstance(token, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{24,128}", token)):
            raise Hold("DIGEST_SENT_UNVERIFIED")
        try:
            raw = path.read_bytes()
            actual_sha = hashlib.sha256(raw).hexdigest()
            manifest = json.loads(raw)
            sent_at = datetime.fromisoformat(manifest["sent_at"])
        except (OSError, ValueError, KeyError, TypeError):
            raise Hold("DIGEST_SENT_UNVERIFIED") from None
        token_sha = hashlib.sha256(token.encode()).hexdigest()
        if (actual_sha != manifest_sha256 or not isinstance(manifest, dict)
                or manifest.get("phase") != "SENT"
                or manifest.get("kind") != "FAMILY_DIGEST_RESPONSE"
                or manifest.get("sender") != self.sender
                or manifest.get("recipient") != self.recipient
                or not isinstance(manifest.get("subject"), str)
                or not manifest["subject"]
                or not isinstance(manifest.get("gmail_id"), str)
                or not manifest["gmail_id"]
                or manifest.get("sent_id") != manifest["gmail_id"]
                or not isinstance(manifest.get("thread_id"), str)
                or not manifest["thread_id"]
                or not isinstance(manifest.get("rfc_message_id"), str)
                or not manifest["rfc_message_id"]
                or manifest.get("form_token_sha256") != token_sha
                or sent_at.tzinfo is None):
            raise Hold("DIGEST_SENT_UNVERIFIED")
        rows = manifest.get("rows")
        if not isinstance(rows, list):
            raise Hold("DIGEST_SENT_UNVERIFIED")
        response_rows = [r for r in rows
                         if isinstance(r, dict) and r.get("section") == "RESPONSE"]
        if (not response_rows or any(r.get("form_token_sha256") != token_sha
                                     for r in response_rows)):
            raise Hold("DIGEST_SENT_UNVERIFIED")
        try:
            message = self.reader.users().messages().get(
                userId="me", id=manifest["gmail_id"], format="full").execute(
                    num_retries=0)
        except Exception:
            raise Hold("GMAIL_SENT_READ_UNAVAILABLE") from None
        try:
            headers = message["payload"]["headers"]
            observed_at = datetime.fromtimestamp(int(message["internalDate"]) / 1000,
                                                 timezone.utc)
            expected_at = sent_at.astimezone(timezone.utc)
            exact = (message.get("id") == manifest["gmail_id"]
                     and message.get("threadId") == manifest["thread_id"]
                     and isinstance(message.get("labelIds"), list)
                     and "SENT" in message["labelIds"]
                     and _address(_header(headers, "From")) == self.sender
                     and _address(_header(headers, "To")) == self.recipient
                     and _header(headers, "Subject") == manifest["subject"]
                     and _header(headers, "Message-ID") == manifest["rfc_message_id"]
                     and int(observed_at.timestamp() * 1000) ==
                         int(expected_at.timestamp() * 1000))
            if not exact:
                raise Hold("GMAIL_SENT_MISMATCH")
            expected_url = self.form_base + "/form/" + token
            html_body, plain_body = _text_parts(message["payload"])
            parser = _Links()
            parser.feed(html_body)
            if (parser.hrefs.count(expected_url) != 1
                    or (plain_body is not None and expected_url not in plain_body)):
                raise Hold("GMAIL_FORM_LINK_MISMATCH")
        except Hold:
            raise
        except Exception:
            raise Hold("GMAIL_SENT_MISMATCH") from None
        material = {"manifest_sha256": actual_sha, "gmail_id": manifest["gmail_id"],
                    "thread_id": manifest["thread_id"],
                    "rfc_message_id": manifest["rfc_message_id"],
                    "sent_at": observed_at.isoformat(),
                    "form_url_sha256": hashlib.sha256(expected_url.encode()).hexdigest()}
        fingerprint = hashlib.sha256(json.dumps(
            material, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        return SentProof(actual_sha, manifest["gmail_id"],
                         manifest["thread_id"], fingerprint)
