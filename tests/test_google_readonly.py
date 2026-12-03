"""Strict synthetic Google read check: no OAuth or Google network."""
from __future__ import annotations

import base64
import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from family_rsvp import Hold
from family_calendar import activity_from_event, load_config as load_family_config
from google_readonly import (CALENDAR_ONLY_SCOPES, SCOPES, load_config,
                             load_services, read_calendars, start_check)
from v01_integration import collect_sources


class Response:
    def __init__(self, value, calls, label):
        self.value, self.calls, self.label = value, calls, label
    def execute(self, **kwargs):
        assert kwargs == {"num_retries": 0}
        self.calls.append(self.label)
        return self.value


class Gmail:
    def __init__(self):
        self.calls = []
        self.account = "digest@example.invalid"
        self.inbox_next = None
        self.sent_next = "another-page"
        self.bad_sent = False
    def users(self): return self
    def messages(self): return self
    def getProfile(self, **kwargs):
        assert kwargs == {"userId": "me"}
        return Response({"emailAddress": self.account}, self.calls, "profile")
    def list(self, **kwargs):
        assert kwargs["userId"] == "me" and 1 <= kwargs["maxResults"] <= 100
        if kwargs.get("labelIds") == ["SENT"]:
            return Response({"messages": [{"id": "sent-1"}], "nextPageToken": self.sent_next},
                            self.calls, "sent-list")
        assert kwargs["q"] == "newer_than:30d"
        return Response({"messages": [{"id": "invite-1"}], "nextPageToken": self.inbox_next},
                        self.calls, "invite-list")
    def get(self, **kwargs):
        assert kwargs["userId"] == "me"
        if kwargs["id"] == "sent-1":
            assert kwargs["format"] == "metadata"
            return Response({"id": "sent-1", "threadId": "thread-1",
                             "labelIds": [] if self.bad_sent else ["SENT"],
                             "internalDate": "1920000000000",
                             "payload": {"headers": [{"name": name, "value": value} for name, value in
                                (("From", "digest@example.invalid"), ("To", "other@example.invalid"),
                                 ("Subject", "Synthetic Digest"), ("Message-ID", "<synthetic@example.invalid>"))]}},
                            self.calls, "sent-get")
        assert kwargs["id"] == "invite-1" and kwargs["format"] == "full"
        html = base64.urlsafe_b64encode(b"<p>Synthetic invitation</p>").decode().rstrip("=")
        return Response({"id": "invite-1", "payload": {"headers": [
            {"name": "From", "value": "svenskalag@example.invalid"},
            {"name": "Subject", "value": "Kallelse Synthetic Training"}],
            "parts": [{"mimeType": "text/html", "body": {"data": html}}]}},
            self.calls, "invite-get")


class Calendar:
    def __init__(self):
        self.calls = []
        self.incomplete = False
    def events(self): return self
    def list(self, **kwargs):
        assert kwargs["calendarId"] in {"family-source@example.invalid", "subscribed-team@example.invalid"}
        assert kwargs["singleEvents"] is True and kwargs["showDeleted"] is False
        return Response({"items": [{"id": "synthetic-event", "iCalUID": "synthetic@invalid",
                    "start": {"dateTime": "2030-11-23T17:00:00+01:00"},
                    "end": {"dateTime": "2030-11-23T18:00:00+01:00"},
                    "summary": "Synthetic Training"}],
                    "nextPageToken": "more" if self.incomplete else None}, self.calls, "events")


class PagedCalendar:
    def __init__(self, pages):
        self.pages = pages
        self.queries = []
    def events(self): return self
    def list(self, **kwargs):
        self.queries.append(kwargs)
        index = len(self.queries) - 1
        return Response(self.pages[index], [], "page")


def _calendar_config(tmp_path):
    config, _ = _config(tmp_path)
    return replace(config, calendars=(("source@example.invalid", "ical_subscription"),))


def _event(event_id):
    return {"id": event_id, "iCalUID": event_id + "@example.invalid",
            "status": "confirmed", "summary": "Synthetic event",
            "start": {"dateTime": "2030-11-23T17:00:00+01:00"},
            "end": {"dateTime": "2030-11-23T18:00:00+01:00"}}


def _read_pages(tmp_path, pages):
    calendar = PagedCalendar(pages)
    rows = read_calendars(calendar, _calendar_config(tmp_path),
                          now=datetime(2030, 11, 20, tzinfo=timezone.utc))
    return rows, calendar.queries


def test_calendar_empty_items_and_omitted_items_are_complete(tmp_path):
    config = _calendar_config(tmp_path)
    for page in ({"items": []}, {}):
        calendar = PagedCalendar([page])
        rows = read_calendars(calendar, config,
                              now=datetime(2030, 11, 20, tzinfo=timezone.utc))
        assert rows == () and len(calendar.queries) == 1


def test_calendar_one_page(tmp_path):
    rows, queries = _read_pages(tmp_path, [{"items": [_event("one")]}])
    assert [row["event_id"] for row in rows] == ["one"]
    assert "pageToken" not in queries[0]


def test_calendar_multiple_pages_keep_exact_query(tmp_path):
    rows, queries = _read_pages(tmp_path, [
        {"items": [_event("one")], "nextPageToken": "next-1"},
        {"nextPageToken": "next-2"},
        {"items": [_event("two")]},
    ])
    assert [row["event_id"] for row in rows] == ["one", "two"]
    assert [query.get("pageToken") for query in queries] == [None, "next-1", "next-2"]
    assert all({k: v for k, v in query.items() if k != "pageToken"} == queries[0]
               for query in queries)


@pytest.mark.parametrize("page", [None, [], {"items": None}, {"items": {}},
                                     {"items": [_event("one"), {"id": "bad"}]}])
def test_calendar_invalid_response_or_event_holds(tmp_path, page):
    with pytest.raises(Hold) as error:
        _read_pages(tmp_path, [page])
    assert str(error.value) in {"CALENDAR_READ_INCOMPLETE", "CALENDAR_EVENT_UNVERIFIED"}


def test_calendar_repeated_page_token_holds(tmp_path):
    with pytest.raises(Hold, match="^CALENDAR_READ_INCOMPLETE$"):
        _read_pages(tmp_path, [
            {"items": [], "nextPageToken": "again"},
            {"items": [_event("one")], "nextPageToken": "again"},
        ])


def test_calendar_continues_after_tenth_page(tmp_path):
    pages = [{"items": [_event(str(i))], "nextPageToken": f"next-{i}"}
             for i in range(10)] + [{"items": [_event("last")]}]
    calendar = PagedCalendar(pages)
    rows = read_calendars(calendar, _calendar_config(tmp_path),
                          now=datetime(2030, 11, 20, tzinfo=timezone.utc))
    assert len(rows) == 11 and len(calendar.queries) == 11


def test_calendar_unfinished_hundredth_page_holds(tmp_path):
    pages = [{"items": [_event(str(i))], "nextPageToken": f"next-{i}"}
             for i in range(100)]
    calendar = PagedCalendar(pages)
    with pytest.raises(Hold, match="^CALENDAR_READ_INCOMPLETE$"):
        read_calendars(calendar, _calendar_config(tmp_path),
                       now=datetime(2030, 11, 20, tzinfo=timezone.utc))
    assert len(calendar.queries) == 100


def test_missing_optional_status_and_location_keep_source_classifiable(tmp_path):
    config, _ = _config(tmp_path)
    family = load_family_config(Path(__file__).parents[1] /
                                "config/examples/family.example.json")
    config = replace(config, calendars=((family.sources[0].calendar_id,
                                         "ical_subscription"),))
    event = _event("source-1")
    event["summary"] = "Träning syntetisk"
    rows = read_calendars(PagedCalendar([{"items": [event]}]), config,
                          now=datetime(2030, 11, 20, tzinfo=timezone.utc))
    row = next(row for row in rows if row["calendar_id"] == family.sources[0].calendar_id)
    assert row["status"] == "confirmed" and row["location"] == ""
    source = activity_from_event(family, row["calendar_id"], {
        "id": row["event_id"], "iCalUID": row["ical_uid"],
        "status": row["status"], "summary": row["summary"],
        "start": row["start"], "end": row["end"], "location": row["location"]})
    assert source.identity == f"{family.sources[0].calendar_id}:source-1"


def test_explicit_null_status_or_location_still_holds(tmp_path):
    config = _calendar_config(tmp_path)
    for field in ("status", "location"):
        event = {**_event("source-1"), "summary": "Träning syntetisk",
                 "status": "confirmed", "location": ""}
        event[field] = None
        calendar = PagedCalendar([{"items": [event]}])
        rows = read_calendars(calendar, config,
                              now=datetime(2030, 11, 20, tzinfo=timezone.utc))
        assert rows[0][field] is None


def test_collect_sources_accepts_omitted_optional_calendar_fields(tmp_path):
    google, _ = _config(tmp_path)
    family = load_family_config(Path(__file__).parents[1] /
                                "config/examples/family.example.json")
    google = replace(google, sources=(),
                     calendars=((family.sources[0].calendar_id, "ical_subscription"),))
    event = {**_event("source-1"), "summary": "Träning syntetisk",
             "description": "Original source details"}
    calendar = PagedCalendar([{"items": [event]}])
    invitations, activities = collect_sources(
        None, calendar, google, family, None, None,
        now=datetime(2030, 11, 20, tzinfo=timezone.utc),
        authenticated_message=lambda *args: False, provider_inspection=False)
    assert invitations == () and len(activities) == 1
    assert activities[0].child_id == family.sources[0].child_id
    assert activities[0].original_description == "Original source details"


def test_calendar_only_incomplete_source_holds_without_gmail(tmp_path):
    google, _ = _config(tmp_path)
    family = load_family_config(Path(__file__).parents[1] /
                                "config/examples/family.example.json")
    google = replace(google, sources=(),
                     calendars=((family.sources[0].calendar_id, "ical_subscription"),))
    calendar = PagedCalendar([
        {"items": [_event("source-1")], "nextPageToken": "again"},
        {"items": [], "nextPageToken": "again"},
    ])
    with pytest.raises(Hold, match="^CALENDAR_READ_INCOMPLETE$"):
        collect_sources(None, calendar, google, family, None, None,
                        now=datetime(2030, 11, 20, tzinfo=timezone.utc),
                        authenticated_message=lambda *args: False,
                        provider_inspection=False)


def _config(tmp_path):
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    path = root / "google-readonly.json"
    path.write_bytes((Path(__file__).parents[1] /
                      "config/examples/google-readonly.example.json").read_bytes())
    path.chmod(0o600)
    return load_config(path), root


def test_synthetic_gmail_sent_calendar_and_ical_subscription(tmp_path):
    config, _ = _config(tmp_path)
    gmail, calendar = Gmail(), Calendar()
    result = start_check(gmail, calendar, config,
                         now=datetime(2030, 11, 20, tzinfo=timezone.utc))
    assert result == {"gmail_read": True, "sent_read": True, "calendar_read": True,
                      "invitation_candidates": 1, "sent_metadata_sample": 1,
                      "calendar_events": 2, "ical_subscription_events": 1,
                      "external_writes": 0}
    assert gmail.calls == ["profile", "invite-list", "invite-get", "sent-list", "sent-get"]
    assert calendar.calls == ["events", "events"]


@pytest.mark.parametrize("fault", ["account", "gmail_page", "sent_label", "calendar_page"])
def test_incomplete_or_wrong_read_fails_closed(tmp_path, fault):
    config, _ = _config(tmp_path)
    gmail, calendar = Gmail(), Calendar()
    if fault == "account": gmail.account = "wrong@example.invalid"
    if fault == "gmail_page": gmail.inbox_next = "more"
    if fault == "sent_label": gmail.bad_sent = True
    if fault == "calendar_page": calendar.incomplete = True
    with pytest.raises(Exception):
        start_check(gmail, calendar, config,
                    now=datetime(2030, 11, 20, tzinfo=timezone.utc))


def test_private_config_and_exact_scope_loader_never_writes_token(tmp_path):
    config, root = _config(tmp_path)
    assert len(config.calendars) == 2
    token = root / "token.json"
    token.write_text(json.dumps({'scopes': list(SCOPES)}))
    token.chmod(0o600)
    before = token.read_bytes()
    class Credentials:
        scopes = SCOPES
        granted_scopes = SCOPES
        expired = True
        refresh_token = "synthetic-placeholder"
        valid = False
        def refresh(self, request): self.valid = True
        @staticmethod
        def from_authorized_user_file(path, scopes):
            assert path == str(token) and tuple(scopes) == SCOPES
            return Credentials()
    built = []
    def builder(name, version, *, credentials, cache_discovery):
        assert cache_discovery is False
        built.append((name, version))
        return name
    gmail, calendar = load_services(token, credential_type=Credentials,
                                    request_type=object, builder=builder)
    assert (gmail, calendar) == ("gmail", "calendar")
    assert built == [("gmail", "v1"), ("calendar", "v3")]
    assert token.read_bytes() == before
    class Wrong(Credentials):
        scopes = ("https://www.googleapis.com/auth/gmail.send",)
        granted_scopes = scopes
        @staticmethod
        def from_authorized_user_file(path, scopes): return Wrong()
    with pytest.raises(Exception):
        load_services(token, credential_type=Wrong, request_type=object, builder=builder)
    assert token.read_bytes() == before
    token.chmod(0o644)
    with pytest.raises(Exception):
        load_services(token, credential_type=Credentials, request_type=object, builder=builder)


def test_calendar_only_loader_uses_exact_scope_and_never_builds_gmail(tmp_path):
    _, root = _config(tmp_path)
    token = root / "token.json"
    token.write_text(json.dumps({'scopes': list(CALENDAR_ONLY_SCOPES)}))
    token.chmod(0o600)
    before = token.read_bytes()
    requested = []
    built = []

    class Credentials:
        granted_scopes = CALENDAR_ONLY_SCOPES
        expired = False
        refresh_token = None
        valid = True

        @staticmethod
        def from_authorized_user_file(path, scopes):
            assert path == str(token)
            requested.append(tuple(scopes))
            return Credentials()

    def builder(name, version, *, credentials, cache_discovery):
        built.append((name, version))
        assert cache_discovery is False
        return "calendar-client"

    gmail, calendar = load_services(token, calendar_only=True,
                                    credential_type=Credentials,
                                    request_type=object, builder=builder)
    assert gmail is None and calendar == "calendar-client"
    assert requested == [CALENDAR_ONLY_SCOPES]
    assert built == [("calendar", "v3")]
    assert token.read_bytes() == before

    with pytest.raises(Hold, match="^GOOGLE_READER_SCOPE_INVALID$"):
        load_services(token, credential_type=Credentials,
                      request_type=object, builder=builder)
    assert built == [("calendar", "v3")]
    assert token.read_bytes() == before


def test_invalid_loaded_access_with_refresh_token_refreshes_only_in_memory(tmp_path):
    _, root = _config(tmp_path)
    token = root / 'token.json'
    token.write_text(json.dumps({'scopes': list(CALENDAR_ONLY_SCOPES)}))
    token.chmod(0o600)
    before = token.read_bytes()
    called = []

    class Credentials:
        granted_scopes = CALENDAR_ONLY_SCOPES
        expired = False  # Older google-auth drops an expired access token on load.
        token_state = 'INVALID'
        refresh_token = 'synthetic-refresh'
        valid = False

        @staticmethod
        def from_authorized_user_file(path, scopes):
            assert tuple(scopes) == CALENDAR_ONLY_SCOPES
            return Credentials()

        def refresh(self, request):
            called.append('refresh')
            self.valid = True

    def builder(name, version, *, credentials, cache_discovery):
        called.append(name)
        assert name == 'calendar' and cache_discovery is False
        return 'calendar-reader'

    gmail, calendar = load_services(token, calendar_only=True,
        credential_type=Credentials, request_type=object, builder=builder)
    assert gmail is None and calendar == 'calendar-reader'
    assert called == ['refresh', 'calendar']
    assert token.read_bytes() == before


@pytest.mark.parametrize('refresh_present,refresh_fails', [(False, False), (True, True)])
def test_invalid_loaded_access_without_successful_refresh_holds(tmp_path,
                                                                  refresh_present,
                                                                  refresh_fails):
    _, root = _config(tmp_path)
    token = root / 'token.json'
    token.write_text(json.dumps({'scopes': list(CALENDAR_ONLY_SCOPES)}))
    token.chmod(0o600)
    before = token.read_bytes()
    called = []

    class Credentials:
        granted_scopes = CALENDAR_ONLY_SCOPES
        expired = False
        refresh_token = 'synthetic-refresh' if refresh_present else None
        valid = False

        @staticmethod
        def from_authorized_user_file(path, scopes):
            return Credentials()

        def refresh(self, request):
            called.append('refresh')
            if refresh_fails:
                raise RuntimeError('synthetic refresh failure')

    with pytest.raises(Hold, match='^GOOGLE_READER_UNAVAILABLE$'):
        load_services(token, calendar_only=True, credential_type=Credentials,
            request_type=object, builder=lambda *args, **kwargs: called.append('build'))
    assert called == (['refresh'] if refresh_present else [])
    assert token.read_bytes() == before


def test_refresh_scope_expansion_holds_before_calendar_client(tmp_path):
    _, root = _config(tmp_path)
    token = root / 'token.json'
    token.write_text(json.dumps({'scopes': list(CALENDAR_ONLY_SCOPES)}))
    token.chmod(0o600)
    before = token.read_bytes()
    built = []

    class Credentials:
        granted_scopes = CALENDAR_ONLY_SCOPES
        expired = False
        refresh_token = 'synthetic-refresh'
        valid = False

        @staticmethod
        def from_authorized_user_file(path, scopes):
            return Credentials()

        def refresh(self, request):
            self.valid = True
            self.granted_scopes = (*CALENDAR_ONLY_SCOPES,
                'https://www.googleapis.com/auth/calendar.events')

    with pytest.raises(Hold, match='^GOOGLE_READER_UNAVAILABLE$'):
        load_services(token, calendar_only=True, credential_type=Credentials,
            request_type=object, builder=lambda *args, **kwargs: built.append(True))
    assert not built and token.read_bytes() == before


def test_calendar_only_loader_accepts_exact_two_read_scopes_without_gmail_client(tmp_path):
    _, root = _config(tmp_path)
    token = root / "token.json"
    token.write_text(json.dumps({'scopes': list(SCOPES)}))
    token.chmod(0o600)

    class Credentials:
        granted_scopes = SCOPES
        expired = False
        refresh_token = None
        valid = True

        @staticmethod
        def from_authorized_user_file(path, scopes):
            assert tuple(scopes) == SCOPES
            return Credentials()

    built = []
    def builder(name, version, **kwargs):
        built.append(name)
        return 'calendar-client'
    gmail, calendar = load_services(token, calendar_only=True,
        credential_type=Credentials, request_type=object, builder=builder)
    assert gmail is None and calendar == 'calendar-client'
    assert built == ['calendar']


@pytest.mark.parametrize('stored', [
    [],
    [SCOPES[0]],
    [SCOPES[1], SCOPES[1]],
    [SCOPES[1], 'https://www.googleapis.com/auth/gmail.send'],
    [SCOPES[1], 'https://www.googleapis.com/auth/calendar.events'],
    [SCOPES[1], 'https://www.googleapis.com/auth/unknown'],
    [*SCOPES, 'https://www.googleapis.com/auth/gmail.send'],
    None,
])
def test_calendar_only_rejects_disallowed_stored_scopes_before_google_loader(tmp_path, stored):
    _, root = _config(tmp_path)
    token = root / 'token.json'
    token.write_text(json.dumps({'scopes': stored}))
    token.chmod(0o600)
    called = []
    class Credentials:
        @staticmethod
        def from_authorized_user_file(*args):
            called.append(True)
            raise AssertionError('must not load an unapproved grant')
    with pytest.raises(Hold, match='^GOOGLE_READER_SCOPE_INVALID$'):
        load_services(token, calendar_only=True, credential_type=Credentials,
                      request_type=object, builder=lambda *args, **kwargs: None)
    assert not called


def test_calendar_only_rejects_ambiguous_duplicate_scope_field(tmp_path):
    _, root = _config(tmp_path)
    token = root / 'token.json'
    token.write_text('{"scopes":' + json.dumps(list(CALENDAR_ONLY_SCOPES))
                     + ',"scopes":' + json.dumps(list(SCOPES)) + '}')
    token.chmod(0o600)
    with pytest.raises(Hold, match='^GOOGLE_READER_SCOPE_INVALID$'):
        load_services(token, calendar_only=True, credential_type=object,
                      request_type=object, builder=lambda *args, **kwargs: None)


def test_provider_mode_still_rejects_calendar_only_and_extra_write_scope(tmp_path):
    _, root = _config(tmp_path)
    token = root / 'token.json'
    for scopes in (list(CALENDAR_ONLY_SCOPES), [*SCOPES, 'https://www.googleapis.com/auth/gmail.send']):
        token.write_text(json.dumps({'scopes': scopes}))
        token.chmod(0o600)
        with pytest.raises(Hold, match='^GOOGLE_READER_SCOPE_INVALID$'):
            load_services(token, credential_type=object, request_type=object,
                          builder=lambda *args, **kwargs: None)
