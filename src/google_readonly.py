"""Private, bounded Gmail/Calendar read check using A03's Google client pattern.

No interactive OAuth, sender, calendar writer, provider browser or persistence.
Raw Google values are never printed by the CLI.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from pathlib import Path
from typing import Any

from family_rsvp import Hold
from gmail_sent import _text_parts


SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.events.readonly",
)
CALENDAR_ONLY_SCOPES = (SCOPES[1],)


@dataclass(frozen=True, repr=False)
class Config:
    account: str
    gmail_days: int
    gmail_max_messages: int
    sent_max_messages: int
    calendar_max_events: int
    calendar_days: int
    sources: tuple[tuple[str, str], ...]
    calendars: tuple[tuple[str, str], ...]


def _private_file(path: Path) -> bytes:
    path = Path(path)
    if (not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077
            or path.parent.is_symlink() or path.parent.stat().st_mode & 0o077):
        raise Hold("GOOGLE_PRIVATE_FILE_REQUIRED")
    return path.read_bytes()


def _email(value: Any) -> str | None:
    if not isinstance(value, str) or any(c in value for c in "\r\n,;"):
        return None
    address = parseaddr(value)[1].casefold()
    return address if re.fullmatch(r"[^@\s<>]+@[^@\s<>]+", address) else None


def load_config(path: Path) -> Config:
    try:
        value = json.loads(_private_file(path))
        if not isinstance(value, dict) or set(value) != {
            "schema", "account", "gmail_days", "gmail_max_messages",
            "sent_max_messages", "calendar_max_events", "calendar_days",
            "gmail_sources", "calendars"
        } or value["schema"] != 1 or not _email(value["account"]):
            raise ValueError
        for key, upper in (("gmail_days", 90), ("gmail_max_messages", 300),
                           ("sent_max_messages", 20), ("calendar_max_events", 250),
                           ("calendar_days", 180)):
            if type(value[key]) is not int or not 1 <= value[key] <= upper:
                raise ValueError
        sources = value["gmail_sources"]
        if not isinstance(sources, list) or not 0 <= len(sources) <= 20:
            raise ValueError
        selected = []
        for source in sources:
            if (not isinstance(source, dict) or set(source) != {"provider", "address"}
                    or source["provider"] not in {"Svenskalag", "SportAdmin"}
                    or not _email(source["address"])):
                raise ValueError
            selected.append((source["provider"], _email(source["address"])))
        calendars = value["calendars"]
        if not isinstance(calendars, list) or not 1 <= len(calendars) <= 20:
            raise ValueError
        selected_calendars = []
        for item in calendars:
            if (not isinstance(item, dict) or set(item) != {"id", "kind"}
                    or item["kind"] not in {"google", "ical_subscription"}
                    or not isinstance(item["id"], str)
                    or not 1 <= len(item["id"]) <= 250
                    or any(c in item["id"] for c in "\r\n\x00")):
                raise ValueError
            selected_calendars.append((item["id"], item["kind"]))
        if len(set(selected)) != len(selected) or len({c[0] for c in selected_calendars}) != len(selected_calendars):
            raise ValueError
        return Config(value["account"].casefold(), value["gmail_days"],
                      value["gmail_max_messages"], value["sent_max_messages"],
                      value["calendar_max_events"], value["calendar_days"],
                      tuple(selected), tuple(selected_calendars))
    except (OSError, ValueError, KeyError, TypeError):
        raise Hold("GOOGLE_CONFIG_INVALID") from None


def _allowed_scopes(scopes, *, calendar_only=False) -> bool:
    allowed = (frozenset(CALENDAR_ONLY_SCOPES), frozenset(SCOPES)) if calendar_only else (frozenset(SCOPES),)
    return (isinstance(scopes, (list, tuple, set, frozenset))
            and all(isinstance(scope, str) for scope in scopes)
            and len(scopes) == len(set(scopes))
            and frozenset(scopes) in allowed)


def _approved_scopes(credentials, *, calendar_only=False) -> bool:
    scopes = getattr(credentials, "granted_scopes", None) or getattr(credentials, "scopes", None)
    return _allowed_scopes(scopes, calendar_only=calendar_only)


def _stored_scopes(token_path: Path, *, calendar_only=False) -> tuple[str, ...]:
    """Check the stored grant before google-auth can replace scopes in memory."""
    def unique_fields(pairs):
        if len({key for key, _ in pairs}) != len(pairs):
            raise ValueError
        return dict(pairs)
    try:
        value = json.loads(_private_file(token_path), object_pairs_hook=unique_fields)
        scopes = value.get('scopes') if type(value) is dict else None
        if type(scopes) is not list or not _allowed_scopes(scopes, calendar_only=calendar_only):
            raise ValueError
        return tuple(scopes)
    except (ValueError, TypeError, UnicodeError):
        raise Hold('GOOGLE_READER_SCOPE_INVALID') from None


def load_services(token_path: Path, *, calendar_only=False,
                  credential_type=None, request_type=None, builder=None):
    """Reuse production's Credentials/Request/build pattern; refresh in memory."""
    stored_scopes = _stored_scopes(token_path, calendar_only=calendar_only)
    try:
        if credential_type is None:
            from google.oauth2.credentials import Credentials as credential_type
        if request_type is None:
            from google.auth.transport.requests import Request as request_type
        if builder is None:
            from googleapiclient.discovery import build as builder
        credentials = credential_type.from_authorized_user_file(str(token_path), stored_scopes)
        if not _approved_scopes(credentials, calendar_only=calendar_only):
            raise Hold("GOOGLE_READER_SCOPE_INVALID")
        if not credentials.valid and credentials.refresh_token:
            credentials.refresh(request_type())
        if not credentials.valid or not _approved_scopes(credentials, calendar_only=calendar_only):
            raise Hold("GOOGLE_READER_UNAVAILABLE")
        gmail = None if calendar_only else builder("gmail", "v1", credentials=credentials,
                                                   cache_discovery=False)
        calendar = builder("calendar", "v3", credentials=credentials, cache_discovery=False)
        return gmail, calendar
    except Hold:
        raise
    except Exception:
        raise Hold("GOOGLE_READER_UNAVAILABLE") from None


def _one_header(headers, name: str) -> str | None:
    if not isinstance(headers, list):
        return None
    values = [h.get("value") for h in headers if isinstance(h, dict)
              and str(h.get("name", "")).casefold() == name.casefold()]
    return values[0] if len(values) == 1 and isinstance(values[0], str) else None


def _list_ids(requester, *, maximum: int, parameters: dict,
              complete: bool = True) -> tuple[str, ...]:
    ids, token, seen = [], None, set()
    for _ in range(10):
        kwargs = {"userId": "me", "maxResults": min(100, maximum - len(ids)), **parameters}
        if token is not None:
            kwargs["pageToken"] = token
        response = requester.list(**kwargs).execute(num_retries=0)
        refs = response.get("messages", []) if isinstance(response, dict) else None
        if not isinstance(refs, list):
            raise Hold("GMAIL_LIST_INCOMPLETE")
        for ref in refs:
            if not isinstance(ref, dict) or not isinstance(ref.get("id"), str) or not ref["id"]:
                raise Hold("GMAIL_LIST_INCOMPLETE")
            ids.append(ref["id"])
        if len(set(ids)) != len(ids):
            raise Hold("GMAIL_LIST_AMBIGUOUS")
        token = response.get("nextPageToken")
        if token is None or not complete:
            return tuple(ids)
        if (not isinstance(token, str) or not token or token in seen
                or len(ids) >= maximum):
            raise Hold("GMAIL_LIST_INCOMPLETE")
        seen.add(token)
    raise Hold("GMAIL_LIST_INCOMPLETE")


def read_gmail(gmail, config: Config) -> tuple[dict, ...]:
    profile = gmail.users().getProfile(userId="me").execute(num_retries=0)
    if not isinstance(profile, dict) or _email(profile.get("emailAddress")) != config.account:
        raise Hold("GMAIL_ACCOUNT_MISMATCH")
    messages = gmail.users().messages()
    ids = _list_ids(messages, maximum=config.gmail_max_messages,
                    parameters={"q": f"newer_than:{config.gmail_days}d"})
    sources = dict((address, provider) for provider, address in config.sources)
    found = []
    for message_id in ids:
        message = messages.get(userId="me", id=message_id,
                               format="full").execute(num_retries=0)
        if not isinstance(message, dict) or message.get("id") != message_id:
            raise Hold("GMAIL_MESSAGE_UNVERIFIED")
        payload = message.get("payload")
        headers = payload.get("headers") if isinstance(payload, dict) else None
        sender = _email(_one_header(headers, "From"))
        provider = sources.get(sender)
        if provider is None:
            continue
        subject = _one_header(headers, "Subject")
        if not subject or len(subject) > 300:
            raise Hold("GMAIL_INVITATION_UNVERIFIED")
        html, plain = _text_parts(payload)
        if not html.strip():
            raise Hold("GMAIL_INVITATION_UNVERIFIED")
        # From alone is not provider authentication. This is a candidate only.
        found.append({"provider": provider, "subject": subject,
                      "html": html, "plain": plain, "message_id": message_id,
                      "sender": ((parseaddr(_one_header(headers, "From") or "")[0] or sender)
                                 if provider == "Svenskalag" else sender),
                      "internal_date": message.get("internalDate")})
    return tuple(found)


def read_sent_metadata(gmail, config: Config) -> tuple[dict, ...]:
    messages = gmail.users().messages()
    ids = _list_ids(messages, maximum=config.sent_max_messages,
                    parameters={"labelIds": ["SENT"]}, complete=False)
    found = []
    for message_id in ids:
        message = messages.get(userId="me", id=message_id, format="metadata",
                               metadataHeaders=["From", "To", "Subject", "Message-ID"]).execute(num_retries=0)
        if (not isinstance(message, dict) or message.get("id") != message_id
                or "SENT" not in message.get("labelIds", [])
                or not isinstance(message.get("threadId"), str)
                or not isinstance(message.get("internalDate"), str)):
            raise Hold("GMAIL_SENT_UNVERIFIED")
        headers = message.get("payload", {}).get("headers")
        if any(_one_header(headers, name) is None for name in
               ("From", "To", "Subject", "Message-ID")):
            raise Hold("GMAIL_SENT_UNVERIFIED")
        found.append({"id": message_id, "thread_id": message["threadId"]})
    return tuple(found)


def read_calendars(calendar, config: Config, *, now: datetime) -> tuple[dict, ...]:
    if now.tzinfo is None:
        raise Hold("CLOCK_UNVERIFIED")
    start = now.astimezone(timezone.utc)
    end = start + timedelta(days=config.calendar_days)
    rows = []
    # Match the proven production Family reader's 100-page bound. A remaining
    # continuation token after the final page is still incomplete and HOLD.
    max_pages = 100
    for calendar_id, kind in config.calendars:
        parameters = {
            "calendarId": calendar_id,
            "timeMin": start.isoformat().replace("+00:00", "Z"),
            "timeMax": end.isoformat().replace("+00:00", "Z"),
            "maxResults": config.calendar_max_events,
            "singleEvents": True,
            "showDeleted": False,
            "fields": "items(id,iCalUID,status,start,end,summary,description,location),nextPageToken",
        }
        token, seen = None, set()
        for page in range(max_pages):
            kwargs = {**parameters, **({"pageToken": token} if token is not None else {})}
            response = calendar.events().list(**kwargs).execute(num_retries=0)
            if not isinstance(response, dict):
                raise Hold("CALENDAR_READ_INCOMPLETE")
            # Google may omit items when the page is empty, including a page
            # that still carries a continuation token.
            events = response.get("items", [])
            if not isinstance(events, list):
                raise Hold("CALENDAR_READ_INCOMPLETE")
            for event in events:
                if (not isinstance(event, dict) or not isinstance(event.get("id"), str)
                        or not isinstance(event.get("start"), dict)
                        or not isinstance(event.get("end"), dict)
                        or not (event["start"].get("dateTime") or event["start"].get("date"))):
                    raise Hold("CALENDAR_EVENT_UNVERIFIED")
                rows.append({"calendar_id": calendar_id, "kind": kind,
                             "event_id": event["id"], "ical_uid": event.get("iCalUID"),
                             "start": event["start"], "end": event["end"],
                             "summary": event.get("summary"),
                             "description": event.get("description", ""),
                             "status": event.get("status", "confirmed"),
                             "location": event.get("location", "")})
            next_token = response.get("nextPageToken")
            if next_token is None:
                break
            if (not isinstance(next_token, str) or not next_token
                    or next_token in seen or page + 1 >= max_pages):
                raise Hold("CALENDAR_READ_INCOMPLETE")
            seen.add(next_token)
            token = next_token
    return tuple(rows)


def start_check(gmail, calendar, config: Config, *, now: datetime) -> dict:
    candidates = read_gmail(gmail, config)
    sent = read_sent_metadata(gmail, config)
    events = read_calendars(calendar, config, now=now)
    return {"gmail_read": True, "sent_read": True, "calendar_read": True,
            "invitation_candidates": len(candidates), "sent_metadata_sample": len(sent),
            "calendar_events": len(events),
            "ical_subscription_events": sum(row["kind"] == "ical_subscription" for row in events),
            "external_writes": 0}


def main() -> None:
    root = Path(os.environ.get("FAS_PRIVATE_ROOT", "/app/private/google"))
    try:
        if not root.is_dir() or root.is_symlink() or root.stat().st_mode & 0o077:
            raise Hold("GOOGLE_PRIVATE_DIR_REQUIRED")
        config = load_config(root / "google-readonly.json")
        gmail, calendar = load_services(root / "token.json")
        result = start_check(gmail, calendar, config, now=datetime.now(timezone.utc))
        print(json.dumps(result, sort_keys=True), flush=True)
    except Exception as error:
        reason = str(error)
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,80}", reason):
            reason = "GOOGLE_READ_CHECK_FAILED"
        print(json.dumps({"status": "HOLD", "reason": reason}), flush=True)
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
